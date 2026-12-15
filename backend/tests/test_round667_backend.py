"""Putaran 667: pencocokan kode splitter hanya melipat ASCII.

Putaran 660 membuat kode manual non-ASCII tersimpan apa adanya
("ßX-01B0101" bukan "SSX-01B0101"), tetapi pencocokan token device
ke kolom code masih memakai str.upper(): ß -> SS, ﬀ -> FF,
ſ -> S, ı -> I. Token odb_SSX-01B0101-Barat dari description
perangkat karena itu cocok ke master berkode ßX-01B0101 yang
namanya tidak memuat awalan kode, dan ONU terikat ke splitter
lain (kapasitas, zone, PON master itu) alih-alih master
SSX-01B0101 sungguhan atau master baru. Ember find_splitters_bulk
melipat dengan cara yang sama, jadi jalur massal semenit dan
jalur get_or_create sama-sama menyeberangkan identitas.
"""

import pytest

from app.services import master_data_service
from app.services.master_data_service import _coded_splitter_matches

NON_ASCII_UPPER_TO_ASCII = ["ß", "ﬀ", "ſ", "ı"]


@pytest.mark.parametrize("char", NON_ASCII_UPPER_TO_ASCII)
def test_kode_splitter_non_ascii_tidak_cocok_token_ascii(char):
    row_code = f"{char}X-01B0101"
    token_code = f"{char.upper()}X-01B0101"
    assert not _coded_splitter_matches(
        "Barat PDAM Timur Raya", row_code, token_code, "Barat")


def test_kode_splitter_ascii_tetap_tidak_peka_huruf():
    # Baris warisan berhuruf kecil tetap master yang sama.
    assert _coded_splitter_matches(
        "Barat PDAM Timur Raya", "wng-01b0101", "WNG-01B0101", "Barat")
    assert not _coded_splitter_matches(
        "Barat PDAM Timur Raya", "WNG-01B0102", "WNG-01B0101", "Barat")


class _BulkDb:
    def __init__(self, rows):
        self._rows = rows

    async def execute(self, stmt):
        assert "FROM splitters" in str(stmt)
        return list(self._rows)


async def test_find_splitters_bulk_tidak_menyeberangkan_kode_non_ascii():
    rows = [
        # Master berkode ßX ber-id lebih kecil: lipatan upper()
        # lama menaruhnya di ember SSX dan memenangkannya.
        (70, "Barat PDAM Timur Raya", "ßX-01B0101", 11, 2, 1),
        (71, "Barat PDAM Timur Raya", "SSX-01B0101", 11, 2, 1),
    ]
    name = "SSX-01B0101-Barat"
    reqs = [(master_data_service.splitter_key(name, 11), name, 11)]
    found, legacy, _zones, _cand = await \
        master_data_service.find_splitters_bulk(
            _BulkDb(rows), olt_id=1, requests=reqs)
    assert found[reqs[0][0]][0] == 71
    assert not legacy


async def test_find_splitters_bulk_kode_non_ascii_saja_tidak_ditemukan():
    rows = [(70, "Barat PDAM Timur Raya", "ßX-01B0101", 11, 2, 1)]
    name = "SSX-01B0101-Barat"
    reqs = [(master_data_service.splitter_key(name, 11), name, 11)]
    found, _legacy, _zones, _cand = await \
        master_data_service.find_splitters_bulk(
            _BulkDb(rows), olt_id=1, requests=reqs)
    assert found == {}
