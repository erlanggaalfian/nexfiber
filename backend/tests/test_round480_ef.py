"""Putaran 480 (rotasi E kinerja + F tes).

find_splitters_bulk berjalan pada tiap siklus sinkron metadata
semenit per OLT. Statement-nya memuat seluruh splitter global,
splitter OLT ini, dan splitter tanpa zone (bisa ribuan baris),
lalu tiap token ODP berbeda memindai SELURUH baris itu:
_coded_splitter_matches menjalankan regex split_odp_name per
baris per token berkode, dan jalur tanpa kode menjalankan
_splitter_name_key per baris per token. Biaya tumbuh sebagai
token x baris padahal kandidat tiap token ditentukan kodenya
(atau pasangan kunci-nama+zone): baris cukup diindeks sekali
per panggilan, lalu token hanya menilai embernya.

Semantik pemenang tidak berubah: ember kode adalah himpunan
persis baris yang bisa lolos _coded_splitter_matches untuk
kode itu (kode awalan nama, atau kolom code bila nama tanpa
awalan kode), dan saringan label/awalan/OLT tetap dinilai
helper yang sama atas ember itu.
"""

from app.services import master_data_service as svc


class _Db:
    def __init__(self, rows):
        self._rows = rows
        self.statements = 0

    async def execute(self, _stmt):
        self.statements += 1
        return list(self._rows)


def _fixture():
    rows = []
    # 120 splitter berkode berlabel, kode berbeda semua.
    for i in range(120):
        code = f"WNG-01B{1000 + i}"
        rows.append((1000 + i, f"{code}-Barat", code, 11, 2, 1))
    # 120 splitter tanpa kode di zone yang sama.
    for i in range(120):
        rows.append((2000 + i, f"ODC Cabang {i}", None, 11, 2, 1))
    reqs = []
    for i in range(40):
        name = f"WNG-01B{1000 + i}-Barat"
        reqs.append((svc.splitter_key(name, 11), name, 11))
    for i in range(40):
        name = f"ODC Cabang {i}"
        reqs.append((svc.splitter_key(name, 11), name, 11))
    return rows, reqs


async def test_find_splitters_bulk_tidak_memindai_semua_baris_per_token(
        monkeypatch):
    rows, reqs = _fixture()
    coded_calls = 0
    real_coded = svc._coded_splitter_matches

    def counting_coded(*args):
        nonlocal coded_calls
        coded_calls += 1
        return real_coded(*args)

    name_key_calls = 0
    real_name_key = svc._splitter_name_key

    def counting_name_key(name):
        nonlocal name_key_calls
        name_key_calls += 1
        return real_name_key(name)

    monkeypatch.setattr(svc, "_coded_splitter_matches", counting_coded)
    monkeypatch.setattr(svc, "_splitter_name_key", counting_name_key)

    db = _Db(rows)
    found, legacy, _zones, _cand = await svc.find_splitters_bulk(
        db, olt_id=1, requests=reqs, existing_ids=set())

    # Kebenaran tidak berubah: 40 token berkode + 40 tanpa kode
    # semuanya ketemu barisnya, tanpa jalur lama.
    assert legacy == set()
    assert len(found) == 80
    for i in range(40):
        assert found[reqs[i][0]][0] == 1000 + i
        assert found[reqs[40 + i][0]][0] == 2000 + i
    assert db.statements == 1

    # Bentuk lama: 40 token berkode x 240 baris = 9.600 penilaian
    # regex, dan kunci nama dihitung ulang per baris per token
    # tanpa kode (40 x 240). Sesudah pengindeksan, penilaian
    # berkode hanya atas ember kode token itu (satu baris per
    # kode di fixture ini) dan kunci nama paling banyak sekali
    # per baris plus penilaian label kandidat.
    assert coded_calls <= 40 * 3, coded_calls
    # Sekali per baris untuk ember, sisanya kunci token tanpa
    # kode dan penilaian label kandidat berkode terpilih.
    assert name_key_calls <= len(rows) + 40 * 6, name_key_calls
