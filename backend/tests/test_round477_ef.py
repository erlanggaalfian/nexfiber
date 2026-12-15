"""Putaran 477 E/F: penanda kotor Graph Data berduplikat.

`_parse_dirty_marker` membatasi jendela dan jumlah onu_ids
(putaran 265), tetapi kinds dan onu_ids duplikat lolos apa
adanya. refresh_rollup mengulang recompute per entri kinds,
jadi penanda suntingan manual berkinds ["traffic"] * 1000
menghitung ulang jendela yang sama seribu kali per siklus,
dan onu_ids duplikat menggembungkan ANY(array) recompute
serta set _marker_blocks pada tiap penilaian seri. Penulis
sah tidak pernah menulis duplikat (delete_range mendupe
kinds, cakupan ONU unik per PK), jadi dedupe urutan
kemunculan pertama tidak mengubah penanda sah.
"""

from datetime import UTC, datetime, timedelta

from app.services import graph_data_service as g


def _marker(**over):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    base = {"kinds": ["traffic"], "start": start.isoformat(),
            "end": (start + timedelta(days=1)).isoformat(),
            "onu_ids": [1, 2, 3]}
    base.update(over)
    return base


def test_kinds_duplikat_didupe_urutan_pertama():
    parsed = g._parse_dirty_marker(_marker(
        kinds=["traffic"] * 1000 + ["signal", "traffic"]))
    assert parsed is not None
    assert parsed["kinds"] == ["traffic", "signal"]


def test_onu_ids_duplikat_didupe_urutan_pertama():
    parsed = g._parse_dirty_marker(_marker(
        onu_ids=[7] * 1000 + [8, 7, 9, 8]))
    assert parsed is not None
    assert parsed["onu_ids"] == [7, 8, 9]


def test_kinds_bukan_daftar_ditolak():
    # JSONB sah selalu daftar; dict {"traffic": 1} sebelumnya
    # terbaca sebagai kinds ["traffic"] lewat iterasi kunci.
    assert g._parse_dirty_marker(_marker(kinds={"traffic": 1})) is None
    assert g._parse_dirty_marker(_marker(kinds="traffic")) is None


def test_penanda_sah_tidak_berubah():
    parsed = g._parse_dirty_marker(_marker(
        kinds=["signal", "traffic"], onu_ids=[3, 1, 2]))
    assert parsed is not None
    assert parsed["kinds"] == ["signal", "traffic"]
    assert parsed["onu_ids"] == [3, 1, 2]
