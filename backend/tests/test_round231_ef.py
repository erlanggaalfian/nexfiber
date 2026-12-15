"""Putaran 231 (E kinerja + F tes).

E231-1: upsert semenit menulis ulang baris yang is not berubah.
sync_unconfigured berjalan tiap 60 seconds dan memanggil
_upsert_pon_ports dengan SELURUH port PON device; ON CONFLICT
DO UPDATE-nya selalu mengeset last_sync_at=now sehingga setiap
baris PonPort di-UPDATE tiap-minute time limit walau ifindex is not berubah
(terukur produksi 2026-12-09: pon_ports 481.967 UPDATE for 136
baris). Upsert pending UnconfiguredOnu on siklus yang sama
meng-UPDATE last_seen_at tiap-minute time limit for baris yang sama
(11.404 UPDATE, 5 baris, 0 persen HOT). Keduanya kini berpenjaga
WHERE on DO UPDATE: baris only ditulis bila Value bermakna
berubah (ifindex/pon_port_id/onu_type IS DISTINCT FROM) or cap
waktunya sudah menua melewati ambang cap yang sama dengan jalur
ONU (SYNC_STAMP_MAX_AGE for last_sync_at PON,
SEEN_STAMP_MAX_AGE for last_seen_at pending). Cap PON dan
pending only dibaca tampilan (PonPortOut.last_sync_at,
PendingOnu.last_seen_at), jadi kesegaran sebatas ambang itu tidak
mengubah makna apa pun selain menekan UPDATE. INSERT baris baru
tidak berubah.

F231-1: reset_module_caches conftest melewatkan dua tugas latar
Graph Data (_stats_refresher_task, _series_warmer_task). Keduanya
tugas asyncio terikat event loop pembuatnya; tes yang gagal
sebelum stop_stats_refresher (atau loop-nya tertutup di tengah)
meninggalkan rujukan tugas loop mati, dan start_stats_refresher
tes berikutnya melihat tugas itu belum done sehingga tidak
membuat penyegar baru. Reset terpusat kini men-None-kan keduanya,
pola yang sama dengan _closing_clients GenieACS (putaran 225).
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services import graph_data_service, sync_service


class _RecordingDb:
    """Sesi palsu berdialek Postgres yang mencatat statement."""

    def __init__(self):
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))
        self.statements: list[str] = []

    async def execute(self, stmt, *_a, **_kw):
        text = str(stmt)
        self.statements.append(text)
        if "FROM pon_ports" in text and text.lstrip().upper().startswith("SELECT"):
            return [(1, 1, 7)]
        return SimpleNamespace(
            rowcount=1,
            scalars=lambda: SimpleNamespace(all=lambda: []),
            all=lambda: [])


def _find(statements: list[str], needle: str) -> str:
    for text in statements:
        if needle in text:
            return text
    raise AssertionError(f"statement {needle!r} not found: {statements}")


# --- E231-1: penjaga upsert semenit ------------------------------------


async def test_upsert_pon_ports_tidak_menulis_baris_tak_berubah():
    db = _RecordingDb()
    await sync_service._upsert_pon_ports(
        db, 9, {(1, 1): 123}, datetime.now(UTC))
    stmt = _find(db.statements, "INSERT INTO pon_ports")
    # DO UPDATE berpenjaga: hanya bila ifindex berubah atau cap
    # last_sync_at menua, bukan UPDATE buta tiap menit.
    assert "IS DISTINCT FROM" in stmt
    assert "last_sync_at" in stmt.split("DO UPDATE")[-1]


class _UncfgDriver:
    async def list_unconfigured(self):
        return [SimpleNamespace(slot=1, port=1,
                                serial_number="HWTC00000001",
                                onu_type="HG8145V5")]

    async def list_pon_ports(self):
        return [SimpleNamespace(slot=1, port=1, ifindex=123)]


async def test_upsert_pending_tidak_menulis_baris_tak_berubah(monkeypatch):
    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase",
        AsyncMock(return_value=None))
    db = _RecordingDb()
    olt = SimpleNamespace(id=9, status=None, last_sync_at=None,
                          last_error=None)
    result = await sync_service.sync_unconfigured(db, olt, _UncfgDriver())
    assert result["found"] == 1
    stmt = _find(db.statements, "INSERT INTO unconfigured_onus")
    assert "IS DISTINCT FROM" in stmt
    assert "last_seen_at" in stmt.split("DO UPDATE")[-1]


# --- F231-1: reset tugas latar Graph Data -------------------------------


def test_reset_module_caches_menolkan_tugas_latar_graph():
    from conftest import reset_module_caches

    graph_data_service._stats_refresher_task = object()
    graph_data_service._series_warmer_task = object()
    reset_module_caches()
    assert graph_data_service._stats_refresher_task is None
    assert graph_data_service._series_warmer_task is None
