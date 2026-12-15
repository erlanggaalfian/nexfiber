"""Putaran 441 E/F: pembaca peta uplink VLAN tidak membanjiri log.

`vlan_service._uplink_ports_out` adalah sanitasi JSONB bersama
jalur tampil daftar VLAN (sampai 5.000 baris per halaman),
set_ports, push_ports, dan sinkron device. Constraint DB
`ck_vlans_uplink_ports` hanya membatasi nilai pada
tagged/untagged; jumlah kunci dan panjang kunci tidak dibatasi.
Bentuk lama menulis satu warning per entri yang dilewati dengan
repr utuh pasangan (kunci, nilai), jadi satu baris korup raksasa
membanjiri journal pada tiap GET daftar VLAN, pola yang sudah
ditutup untuk pembaca JSONB OLT pada putaran 437 tetapi terlewat
pada pembaca peta VLAN ini.
"""

import logging

from app.services import vlan_service


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_uplink_ports_out_vlan_korup_raksasa_satu_ringkas_log(caplog):
    raw = {"gei_1/1/1": "tagged"}
    # 5.000 kunci bukan nama port, 5.000 mode asing pada kunci sah
    # lain, dan duplikat kanonis gei-1/1/1.
    raw.update({f"bukan-port-{i}": "tagged" for i in range(5000)})
    raw.update({f"gei_1/2/{i % 64 + 1}-{i}": "mode-asing"
                for i in range(5000)})
    raw["gei-1/1/1"] = "untagged"
    with caplog.at_level(logging.WARNING,
                         logger="app.services.vlan_service"):
        out = vlan_service._uplink_ports_out(9, raw)
    # Semantik keluaran tidak berubah: entri sah pertama menang.
    assert out == {"gei_1/1/1": "tagged"}
    assert len(_warnings(caplog)) == 1


def test_uplink_ports_out_vlan_kunci_raksasa_tidak_utuh_di_log(caplog):
    raw = {"x" * 100_000: "tagged", "gei_1/1/2": "untagged"}
    with caplog.at_level(logging.WARNING,
                         logger="app.services.vlan_service"):
        out = vlan_service._uplink_ports_out(9, raw)
    assert out == {"gei_1/1/2": "untagged"}
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    # Contoh pertama diringkas short_repr, bukan repr kunci utuh.
    assert len(warnings[0].getMessage()) < 500


def test_uplink_ports_out_vlan_sah_tanpa_warning(caplog):
    raw = {"gei-1/5/1": "tagged", "xgei_1/5/2": "untagged"}
    with caplog.at_level(logging.WARNING,
                         logger="app.services.vlan_service"):
        out = vlan_service._uplink_ports_out(9, raw)
    assert out == {"gei_1/5/1": "tagged", "xgei_1/5/2": "untagged"}
    assert _warnings(caplog) == []
