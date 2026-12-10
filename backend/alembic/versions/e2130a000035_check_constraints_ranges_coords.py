"""Check constraint rentang numerik, koordinat, dan optik.

Putaran 184 B: kelanjutan e2130a000033. Rentang di bawah selama
ini hanya dijaga gerbang tulis aplikasi (skema, service, decoder
perangkat): snmp_version '1'/'2c', VLAN 1..4094, kecepatan
profil 64..10.000.000 kbps, jumlah port katalog 0..32, slot/port
PON mulai 1, penghitung percobaan job, koordinat berpasangan di
dalam rentang bumi, dan rentang telemetri ONU (suhu -40..150,
tegangan 0..30, arus bias 0..200, jarak 1..100000 m). Nilai di
luar rentang adalah nilai mustahil, bukan data sah: tanpa
constraint DB, penulis masa depan atau perbaikan manual
menyimpannya dan pembaca memperlakukannya sebagai
pengukuran/master sungguhan. Constraint membuat DB menolaknya
di titik tulis.

Kolom daya optik (rx/olt_rx/tx di onus dan onu_signal_history)
SENGAJA dikecualikan: artefak warisan (rx 0,00 dari era sebelum
pembatasan penulis, NaN suntingan manual) adalah kenyataan
yang jalur baca dibangun untuk menoleransinya
(core.signal.valid_rx_dbm, penjaga finite, tes putaran 109),
produksi masih memuat 3 baris histori rx=0,00 (2026-11-23/24),
dan constraint rentang akan menggagalkan migrasi pada baris
itu sekaligus menghapus kemampuan menguji toleransi jalur
baca. Penulis masa kini membatasi daya optik sebelum menulis.
max_attempts job juga dikecualikan: nilai 0 warisan dibaca
sapuan klaim worker sebagai anggaran habis (tes putaran 144).

Nilai produksi terverifikasi baca-saja 2026-12-08 sebelum
migrasi ditulis: snmp_version hanya 2c, vlan_id 1..4094,
gemport 5, speed_kbps 1536..9953280, port katalog eth 4 wifi
2..8 voip 0..2, splitter_port tanpa nilai <1, attempts 0..3
dengan max_attempts >=1, koordinat berpasangan tanpa nilai di
luar rentang di onus/zones/splitters/olts, slot/port PON
1..6/1..16, suhu/tegangan/bias/jarak ONU tanpa nilai di luar
rentang. Semua di dalam rentang di bawah.

Revision ID: e2130a000035
Revises: e2130a000034
Create Date: 2026-12-08
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000035"
down_revision: Union[str, None] = "e2130a000034"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LATLON = (
    "(latitude IS NULL) = (longitude IS NULL) AND "
    "(latitude IS NULL OR "
    "(latitude BETWEEN -90 AND 90 AND "
    "longitude BETWEEN -180 AND 180))")

_CHECKS: tuple[tuple[str, str, str], ...] = (
    ("olts", "ck_olts_snmp_version",
     "snmp_version IN ('1', '2c')"),
    ("olts", "ck_olts_cpu_pct",
     "cpu_pct IS NULL OR cpu_pct BETWEEN 0 AND 100"),
    ("olts", "ck_olts_ram_pct",
     "ram_pct IS NULL OR ram_pct BETWEEN 0 AND 100"),
    ("olts", "ck_olts_temperature_c",
     "temperature_c IS NULL OR temperature_c BETWEEN -40 AND 150"),
    ("olts", "ck_olts_latlon", _LATLON),
    ("pon_ports", "ck_pon_ports_slot_port",
     "slot >= 1 AND port >= 1"),
    ("vlans", "ck_vlans_vlan_id",
     "vlan_id BETWEEN 1 AND 4094"),
    ("vlans", "ck_vlans_gemport",
     "gemport IS NULL OR gemport >= 1"),
    ("vlans", "ck_vlans_user_vlan",
     "user_vlan IS NULL OR user_vlan BETWEEN 1 AND 4094"),
    ("speed_profiles", "ck_speed_profiles_speed_kbps",
     "speed_kbps BETWEEN 64 AND 10000000"),
    ("onu_types", "ck_onu_types_port_counts",
     "eth_ports BETWEEN 0 AND 32 AND "
     "wifi_ssids BETWEEN 0 AND 32 AND "
     "voip_ports BETWEEN 0 AND 32"),
    ("onu_presets", "ck_onu_presets_vlan",
     "vlan IS NULL OR vlan BETWEEN 1 AND 4094"),
    ("jobs", "ck_jobs_attempts",
     "attempts >= 0"),
    ("zones", "ck_zones_latlon", _LATLON),
    ("splitters", "ck_splitters_latlon", _LATLON),
    ("splitters", "ck_splitters_insertion_loss_db",
     "insertion_loss_db IS NULL OR "
     "insertion_loss_db BETWEEN 0 AND 99"),
    ("onus", "ck_onus_splitter_port",
     "splitter_port IS NULL OR splitter_port >= 1"),
    ("onus", "ck_onus_temperature_c",
     "temperature_c IS NULL OR temperature_c BETWEEN -40 AND 150"),
    ("onus", "ck_onus_voltage_v",
     "voltage_v IS NULL OR voltage_v BETWEEN 0 AND 30"),
    ("onus", "ck_onus_bias_current_ma",
     "bias_current_ma IS NULL OR "
     "bias_current_ma BETWEEN 0 AND 200"),
    ("onus", "ck_onus_distance_m",
     "distance_m IS NULL OR distance_m BETWEEN 1 AND 100000"),
    ("onus", "ck_onus_latlon", _LATLON),
)


def upgrade() -> None:
    for table, name, condition in _CHECKS:
        op.create_check_constraint(name, table, condition)


def downgrade() -> None:
    for table, name, _condition in reversed(_CHECKS):
        op.drop_constraint(name, table, type_="check")
