"""Putaran 458 (C/D): perbandingan target angka payload job.

Payload job lama/manual bisa membawa id target sebagai string
numerik ("100", "0100", "+100") atau JSON number float (100.0):
payload_id handler menerima bentuk string itu dan mengeksekusi
target yang sama, tetapi gerbang FIFO lintas level
(_fifo_gate_condition._num_eq) hanya cocok untuk JSON number
berrepresentasi teks persis sama, dan anti-tumpuk per target
(active_id_for_olt_payload) membandingkan astext persis.
Akibatnya job tulis baru menyalip job tulis lama bertarget sama
(urutan maksud operator putus) dan klik ganda target yang sama
mengantrekan job kedua. Cabang ACS gerbang yang sama sudah
menerima string numerik sejak putaran 327; dua jalur ini belum.
"""
from datetime import UTC, datetime

from sqlalchemy.dialects import postgresql

from app.repositories import job_repo


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _FakeDb:
    def __init__(self):
        self.stmt = None

    async def scalar(self, stmt):
        self.stmt = stmt
        return None


async def test_active_payload_target_angka_dinilai_numerik():
    db = _FakeDb()
    await job_repo.active_id_for_olt_payload(
        db, 7, "delete_vlan", "vlan_db_id", 100)
    sql = _sql(db.stmt)
    # Bentuk lama: astext = '100' saja, sehingga baris aktif
    # ber-payload "0100"/100.0 tidak terlihat anti-tumpuk.
    assert "CAST" in sql and "NUMERIC" in sql
    assert "jsonb_typeof" in sql


async def test_active_payload_target_teks_tetap_teks():
    db = _FakeDb()
    await job_repo.active_id_for_olt_payload(
        db, 7, "set_port_config", "port", "gei-1/2/3")
    sql = _sql(db.stmt)
    assert "->>" in sql
    assert "NUMERIC" not in sql


def test_fifo_lintas_level_tidak_astext_persis():
    aged, _young = job_repo._claim_stmts(datetime.now(UTC))
    sql = _sql(aged)
    # Kesetaraan astext persis antar payload adalah bentuk lama
    # _num_eq: "100" (string) vs 100 dan 100.0 vs 100 lolos.
    import re

    assert not re.search(
        r"->> 'vlan_db_id'\) = \([^)]*->> 'vlan_id'\)", sql)
    assert "CAST" in sql and "NUMERIC" in sql


def test_diskriminator_kanonis():
    text = job_repo.payload_discriminator_text
    assert text(100) == "100"
    assert text(100.0) == "100"
    assert text("100") == "100"
    assert text("0100") == "100"
    assert text("+100") == "100"
    assert text(" 100 ") == "100"
    assert text(True) == "true"
    assert text("gei-1/2/3") == "gei-1/2/3"
