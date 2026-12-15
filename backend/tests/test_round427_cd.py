"""Putaran 427 C/D: cap terminal masa depan menahan scrub rahasia.

scrub_sensitive_job_results menilai baris terminal "berumur"
hanya dari ``finished_at < now - 1 jam`` (atau updated_at untuk
finished_at NULL). Baris terminal ber-cap jauh di masa depan
(jam melompat mundur sesudah job selesai, suntingan manual)
tidak pernah memenuhi batas itu sampai masa depannya ditambah
1 jam lewat, jadi running_config berkredensial PPPoE dan
payload berpassword bertahan di DB/backup jauh melewati janji
scrub 1 jam, mengikuti jauhnya cap. Kelas yang sama dengan
watermark scrub masa depan (putaran 200 C2) dan heartbeat
worker masa depan (putaran 426): cap masa depan bukan bukti
job baru saja selesai.

Perbaikan: cap terminal lebih dari satu jendela scrub (1 jam)
di depan sekarang ikut dinilai berumur. Toleransi satu jendela
menjaga selisih jam kecil: job yang benar-benar baru selesai
dengan cap beberapa menit di depan tetap menunggu jendelanya,
dan yang capnya lebih jauh dari itu tidak punya bukti
kesegaran yang bisa dipercaya.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.services import housekeeping_service


class _ScrubDb:
    def __init__(self, now):
        self.stmts = []
        # Watermark harus relatif terhadap ``now`` tetap yang
        # diteruskan ke scrub, bukan jam nyata (putaran 553 F):
        # bentuk lama memakai datetime.now(UTC) - 1 hari, jadi
        # begitu tanggal nyata melewati ``now`` tetap tes ini,
        # watermark terbaca sebagai cap masa depan, _parse_
        # scrub_watermark membuangnya (pindai penuh, perilaku
        # produksi yang benar sejak putaran 200), jendela
        # finished_at > lower hilang, dan tes gagal selamanya
        # walau cabang aged masa depannya utuh. Kegagalan lama
        # tunggal suite sejak 2026-12-14 adalah bom waktu ini.
        self._watermark = (now - timedelta(days=1)).isoformat()

    async def get(self, _model, _key):
        return SimpleNamespace(
            value={"finished_before": self._watermark})

    async def execute(self, stmt):
        self.stmts.append(stmt)
        if stmt.is_select and "settings" in str(stmt):
            row = SimpleNamespace(
                value={"finished_before": self._watermark})
            return SimpleNamespace(
                scalar_one_or_none=lambda: row,
                scalars=lambda: [])
        return SimpleNamespace(scalars=lambda: [])

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_scrub_cap_terminal_masa_depan_ikut_berumur():
    now = datetime(2026, 12, 13, 5, 0, tzinfo=UTC)
    db = _ScrubDb(now)
    await housekeeping_service.scrub_sensitive_job_results(db, now=now)
    # Pernyataan pertama adalah loop result sensitif; predikat
    # aged-nya dipakai bersama semua loop scrub.
    compiled = db.stmts[0].compile(dialect=postgresql.dialect())
    sql = str(compiled)
    params = list(compiled.params.values())
    future_bound = now + timedelta(
        hours=housekeeping_service.SENSITIVE_SCRUB_AFTER_HOURS)
    # Cabang masa depan untuk finished_at dan untuk updated_at
    # (finished_at NULL), keduanya ber-batas now + satu jendela.
    # Satu dari batas bawah watermark, satu cabang masa depan aged.
    assert sql.count("finished_at >") >= 2
    assert sql.count("updated_at >") >= 1
    assert params.count(future_bound) >= 2
    # Batas lama tetap ada: yang selesai lebih dari 1 jam lalu.
    assert now - timedelta(
        hours=housekeeping_service.SENSITIVE_SCRUB_AFTER_HOURS) in params
    # Batas bawah jendela watermark ikut hadir: watermark
    # (now - 1 hari) dikurangi tumpang tindih jendela.
    assert now - timedelta(days=1) \
        - housekeeping_service.SCRUB_WINDOW_OVERLAP in params


@pytest.mark.asyncio
async def test_scrub_watermark_masa_depan_pindai_penuh_aged_utuh():
    # Pin akar kegagalan lama putaran 553 F: watermark sesudah
    # ``now`` adalah rusak (putaran 200), jadi jendela batas
    # bawah hilang dan scrub memindai penuh, tetapi cabang
    # aged masa depan finished_at/updated_at tetap ada.
    # Perilaku ini benar di produksi; yang salah dulu hanya
    # watermark palsu tes yang mengikuti jam nyata.
    now = datetime(2026, 12, 13, 5, 0, tzinfo=UTC)
    db = _ScrubDb(now + timedelta(days=2))
    await housekeeping_service.scrub_sensitive_job_results(db, now=now)
    compiled = db.stmts[0].compile(dialect=postgresql.dialect())
    sql = str(compiled)
    params = list(compiled.params.values())
    future_bound = now + timedelta(
        hours=housekeeping_service.SENSITIVE_SCRUB_AFTER_HOURS)
    # Hanya cabang aged masa depan, tanpa finished_at > lower.
    assert sql.count("finished_at >") == 1
    assert sql.count("updated_at >") >= 1
    assert params.count(future_bound) >= 2
