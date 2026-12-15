"""Putaran 457 A/B: teks dan daftar potret uplink JSONB.

Angka InterfaceOut sudah dibingkai domain parser (putaran 371),
tetapi field teksnya masih str polos: potret warisan atau
suntingan manual berteks raksasa, bukan-teks, members raksasa
atau berduplikat, dan kind asing lolos apa adanya ke respons
tab Uplink, atau bukan-teks menggagalkan validasi sehingga
_snapshot_interfaces membuang SELURUH potret dan memaksa baca
live CLI 7-60 detik padahal baris lain sah. Teks di luar
bingkai parser adalah tanpa bacaan (None), members disaring
dan didedupe berplafon, kind hanya physical/smartgroup, dan
baris potret dinilai satu-satu: baris rusak atau duplikat nama
dilewati, baris sah tetap tampil, semua rusak berarti potret
tidak ada (baca live), bukan daftar kosong karangan.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.olt import InterfaceOut
from app.services import olt_service


def test_teks_uplink_raksasa_dan_bukan_teks_tanpa_bacaan():
    row = InterfaceOut(
        name="xgei_1/19/1", media="x" * 5000, auto_nego=123,
        speed=["1000"], duplex="full", link="up",
        description="d" * 5000, mode="trunk",
        tagged_vlans="1," * 20000, untagged_vlans="100,200",
        lacp_mode="active")
    assert row.name == "xgei_1/19/1"
    assert row.media is None
    assert row.auto_nego is None
    assert row.speed is None
    assert row.duplex == "full"
    assert row.link == "up"
    assert row.description is None
    assert row.mode == "trunk"
    assert row.tagged_vlans is None
    assert row.untagged_vlans == "100,200"
    assert row.lacp_mode == "active"


def test_teks_uplink_sah_tetap():
    tagged = ",".join(str(v) for v in range(1, 4095))
    row = InterfaceOut(
        name="smartgroup1", kind="smartgroup", media="optical",
        description="Uplink ke core", mode="trunk",
        tagged_vlans=tagged, lacp_mode="802.3ad",
        members=["xgei_1/19/1", "xgei_1/19/2"])
    assert row.description == "Uplink ke core"
    assert row.tagged_vlans == tagged
    assert row.members == ["xgei_1/19/1", "xgei_1/19/2"]


def test_members_uplink_disaring_dedupe_berplafon():
    row = InterfaceOut(
        name="smartgroup1", kind="smartgroup",
        members=["xgei_1/19/1", "xgei_1/19/1", 123, None,
                 "x" * 5000, " xgei_1/19/2 "]
        + [f"gei_1/1/{i}" for i in range(1, 400)])
    assert row.members[:2] == ["xgei_1/19/1", "xgei_1/19/2"]
    assert len(row.members) == 256
    assert len(set(row.members)) == 256
    rusak = InterfaceOut(name="smartgroup1", kind="smartgroup",
                         members="xgei_1/19/1")
    assert rusak.members is None


def test_kind_dan_nama_uplink_asing_ditolak():
    with pytest.raises(ValidationError):
        InterfaceOut(name="xgei_1/19/1", kind="virtual")
    with pytest.raises(ValidationError):
        InterfaceOut(name="x" * 5000)
    with pytest.raises(ValidationError):
        InterfaceOut(name="  ")
    with pytest.raises(ValidationError):
        InterfaceOut(name=123)


def _snapshot(olt_id, raw):
    olt_service._interfaces_cache.pop(olt_id, None)
    olt = SimpleNamespace(
        id=olt_id, uplink_snapshot=raw,
        uplink_snapshot_at=datetime.now(timezone.utc))
    try:
        return olt_service._snapshot_interfaces(olt)
    finally:
        olt_service._interfaces_cache.pop(olt_id, None)


def test_potret_satu_baris_rusak_tidak_membuang_semua():
    snapshot = _snapshot(457001, [
        {"name": "xgei_1/19/1", "link": "up", "media": 123},
        {"name": 123, "link": "up"},
        "bukan-objek",
        {"name": "xgei_1/19/1", "link": "down"},
        {"name": "smartgroup1", "kind": "smartgroup",
         "members": ["xgei_1/19/1", "xgei_1/19/1"]},
    ])
    assert snapshot is not None
    rows, _at = snapshot
    assert [r.name for r in rows] == ["xgei_1/19/1", "smartgroup1"]
    assert rows[0].link == "up"
    assert rows[0].media is None
    assert rows[1].members == ["xgei_1/19/1"]


def test_potret_semua_rusak_berarti_tidak_ada():
    assert _snapshot(457002, [{"name": 123}, "rusak"]) is None
    snapshot = _snapshot(457003, [])
    assert snapshot is not None
    assert snapshot[0] == []


def test_potret_uplink_berplafon_baris():
    raw = [{"name": f"gei_1/{slot}/{port}"}
           for slot in range(1, 65) for port in range(1, 65)]
    snapshot = _snapshot(457004, raw)
    assert snapshot is not None
    rows, _at = snapshot
    assert len(rows) == 2048
    assert len({r.name for r in rows}) == 2048
