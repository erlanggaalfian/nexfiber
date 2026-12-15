"""Putaran 452 area C/D: kegagalan sinkron metadata SNMP tidak
menulis kolom kesehatan OLT.

sync_onu_metadata adalah bulkwalk SNMP berkala semenit (nama,
deskripsi, tipe, serial), bukan pemilik status kesehatan: suksesnya
tidak menandai OLT online (sync_onu_metadata_snmp tidak memanggil
_mark_olt_ok) dan docstring-nya menjanjikan job gagal jujur tanpa
mengubah apa pun, siklus CLI berikutnya menyusul. Tetapi
NO_STATUS_MARK_JOBS hanya mengecualikan sampler trafik dan sinkron
optik, sesama bulkwalk SNMP bukan pemilik status, sehingga satu
walk metadata yang timeout di bawah beban (empat bulkwalk sejajar)
menandai OLT unreachable dan menimpa last_error padahal sinkron
status semenit yang sama baru membuktikan agen SNMP menjawab.
Kesehatan OLT tetap milik sync_onu_status/sync_olt_metrics/
test_connection (STATUS_OWNER_JOBS).
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from app.core.exceptions import DriverError
from app.worker import main as worker

# Pesan persis kegagalan walk metadata: bulkwalk SNMP yang agennya
# diam sesudah retry transport (transport/snmp.py).
_WALK_TIMEOUT = DriverError(
    "SNMP walk 1.3.6.1.4.1.3902.1012.3.28.1.2 failed: "
    "No SNMP response received before timeout")


class _Db:
    def __init__(self, olt):
        self.olt = olt

    async def get(self, _model, _ident, **_kw):
        return self.olt

    async def execute(self, stmt):
        if getattr(stmt, "is_update", False) and stmt.table.name == "olts":
            # Penanda unreachable UPDATE dua kolom (591): terapkan ke
            # namespace OLT palsu seperti mutasi instance lama.
            for column, value in stmt._values.items():
                if column.key != "updated_at":
                    setattr(self.olt, column.key,
                            getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0, first=lambda: None)


def _job(job_type):
    return SimpleNamespace(
        id=452, job_type=job_type, status="running",
        attempts=1, max_attempts=3, olt_id=31, onu_id=None,
        created_by=None, started_at=datetime.now(UTC))


def _olt():
    return SimpleNamespace(status="online", last_error=None)


def test_metadata_walk_timeout_tidak_menandai_olt_unreachable():
    olt = _olt()
    job = _job("sync_onu_metadata")
    message = asyncio.run(
        worker._apply_failure_outcome(_Db(olt), job, _WALK_TIMEOUT))
    # Job tetap gagal jujur dengan sebab walk-nya; hanya kolom
    # kesehatan OLT yang tidak disentuh job bukan pemilik status.
    assert "No SNMP response" in message
    assert olt.status == "online"
    assert olt.last_error is None
    assert "sync_onu_metadata" in worker.NO_STATUS_MARK_JOBS


def test_status_owner_walk_timeout_tetap_menandai_unreachable():
    # Kontrol: pemilik status yang gagal timeout tetap bukti
    # konektivitas dan tetap menandai OLT unreachable.
    olt = _olt()
    job = _job("sync_onu_status")
    asyncio.run(
        worker._apply_failure_outcome(_Db(olt), job, _WALK_TIMEOUT))
    assert olt.status == "unreachable"
    assert olt.last_error is not None
