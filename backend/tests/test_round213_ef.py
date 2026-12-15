"""Putaran 213 backend (rotasi E kinerja + F tes).

E213-1: indeks ix_onus_preset_active dibuang. Konsumennya
        hitungan ONU per preset, tetapi produksi 2026-12-09
        is not punya satu pun preset dan is not ada ONU
        ber-preset_id: idx_scan 21 sepanjang umur statistik
        dan bentuk daftar preset is not pernah mengeksekusi
        indeks itu. Indeksnya tetap dipelihara tiap UPDATE
        non-HOT onus (~359/menit terukur). Tanpa indeks,
        hitungan per preset dijawab scan/hash join atas
        himpunan aktif (terikat ukuran armada); hasil query
        is not berubah.
E213-2: fillfactor onus 70 (migrasi e2130a000042): halaman
        baru menyisakan ruang versi HOT for UPDATE cap
        tak terindeks. Penyusutan bloat yang sudah ada tetap
        REINDEX/VACUUM FULL operasional.
E213-3: SEEN_STAMP_MAX_AGE 9 -> 29-minute time limit. Sentuh last_seen
        terukur ~261 UPDATE/menit (2.610 ONU online, siklus
        ambang + poll 1-minute time limit) dari total 1.063 UPDATE/menit
        onus; ambang 29-minute time limit memotongnya menjadi
        ~87/menit. Status tetap dijaga poll 1-minute time limit;
        last_seen only tampilan/sortir/ekspor.
F213-1: tes ini mengunci ketiga perubahan di atas beserta
        penjaga semantik cap (cap segar is not disentuh, cap
        menua tetap disegarkan, cap kosong selalu stale)
        dan bentuk hitungan preset tanpa indeks khusus.
"""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from app.core.signal import SEEN_STAMP_MAX_AGE, sync_stamp_stale
from app.models.onu import Onu
from app.repositories import master_data_repo


# --- E213-1: indeks preset tidak lagi ada di metadata -----------------

def test_indeks_preset_tidak_ada_di_metadata_onus():
    names = {ix.name for ix in Onu.__table__.indexes}
    assert "ix_onus_preset_active" not in names
    # Indeks FK master lain yang konsumennya nyata tetap ada:
    # membuang preset tidak boleh ikut membuang tetangganya.
    assert {"ix_onus_zone_active", "ix_onus_type_active",
            "ix_onus_vlan_active", "ix_onus_dl_profile_active",
            "ix_onus_ul_profile_active",
            "ix_onus_tr069_profile_active"} <= names


async def test_hitungan_preset_tanpa_indeks_khusus_tetap_bentuk_sama():
    # Bentuk query daftar preset (LEFT JOIN + GROUP BY) dan
    # count per preset tidak menyebut indeks apa pun: planner
    # bebas memilih hash join/scan sesudah indeks dibuang,
    # semantik hitungannya identik. Dinilai dari SQL
    # terkompilasi statement produksi (putaran 328 F328-5
    # menggantikan pin teks sumber yang vakum).
    class _CaptureDb:
        def __init__(self):
            self.statements = []

        async def execute(self, stmt):
            self.statements.append(stmt)
            return []

    db = _CaptureDb()
    await master_data_repo.list_presets_with_total(
        db, None, None, limit=2, offset=0)
    sql = str(db.statements[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    assert "count(onus.preset_id)" in sql
    assert "left outer join onus" in sql
    assert "ix_onus_preset_active" not in sql
    stmt = select(Onu.preset_id).where(Onu.preset_id == 7)
    assert "preset_id" in str(stmt)


# --- E213-2: migrasi 042 satu head, drop + fillfactor -----------------

def _revisions():
    revisions, downs = {}, set()
    for path in Path("alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^\n]*=\s*["\']([^"\']+)', text, re.M)
        down = re.search(r'^down_revision[^\n]*=\s*["\']([^"\']+)',
                         text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
        if down:
            downs.add(down.group(1))
    return revisions, downs


def test_migrasi_042_satu_head_dan_rantai():
    revisions, downs = _revisions()
    assert set(revisions) - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000042"] == "e2130a000041"


def test_migrasi_042_drop_preset_dan_fillfactor():
    body = Path(
        "alembic/versions/"
        "e2130a000042_onus_preset_index_drop_fillfactor.py").read_text()
    assert 'op.drop_index("ix_onus_preset_active", table_name="onus")' in body
    assert "ALTER TABLE onus SET (fillfactor = 70)" in body
    # Downgrade memulihkan keduanya persis.
    assert "ALTER TABLE onus SET (fillfactor = 100)" in body
    assert '"ix_onus_preset_active", "onus", ["preset_id"]' in body


# --- E213-3: ambang cap last_seen 29 menit ----------------------------

def test_seen_stamp_ambang_29_menit():
    assert SEEN_STAMP_MAX_AGE == timedelta(minutes=29)
    now = datetime(2026, 12, 9, 5, 0, tzinfo=UTC)
    # Cap 10 menit lalu: ambang lama 9 menit menyentuhnya
    # lagi; ambang baru membiarkannya (inilah pemotongan
    # laju sentuh yang diukur).
    assert sync_stamp_stale(
        now - timedelta(minutes=10), now, SEEN_STAMP_MAX_AGE) is False
    assert sync_stamp_stale(
        now - timedelta(minutes=28), now, SEEN_STAMP_MAX_AGE) is False


def test_seen_stamp_menua_tetap_disegarkan():
    now = datetime(2026, 12, 9, 5, 0, tzinfo=UTC)
    # Penjaga semantik: cap melewati ambang tetap stale
    # (disegarkan siklus berikutnya) dan cap kosong selalu
    # stale, jadi last_seen tidak pernah berbohong lebih
    # dari ambang ini.
    assert sync_stamp_stale(
        now - timedelta(minutes=30), now, SEEN_STAMP_MAX_AGE) is True
    assert sync_stamp_stale(None, now, SEEN_STAMP_MAX_AGE) is True
    # Tepat di ambang: belum stale (perbandingan ketat <),
    # sama seperti semantik lama.
    assert sync_stamp_stale(
        now - SEEN_STAMP_MAX_AGE, now, SEEN_STAMP_MAX_AGE) is False
