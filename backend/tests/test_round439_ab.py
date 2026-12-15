"""Putaran 439 A/B: last_poll_at status sistem hanya OLT aktif.

Dashboard menurunkan last_poll_at hanya dari OLT aktif (OLT nonaktif
tidak dipoll lagi, cap sinkronnya membeku). Endpoint status sistem
memakai olt_repo.last_sync_stmt dengan scope_olt_ids polos, dan
statement itu hanya menyaring deleted_at: OLT nonaktif ber-last_sync
terbaru membuat header mengklaim polling segar padahal armada aktif
sudah lama tidak tersinkron. Statement yang sama wajib menyaring
is_active sendiri, seperti status_counts_and_last_sync.
"""
from sqlalchemy.dialects import postgresql

from app.repositories import olt_repo


def _sql(scope) -> str:
    return str(olt_repo.last_sync_stmt(scope).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def test_last_sync_stmt_hanya_olt_aktif():
    sql = _sql(None)
    assert "olts.deleted_at IS NULL" in sql
    assert "olts.is_active IS true" in sql


def test_last_sync_stmt_scope_tetap_diterapkan():
    sql = _sql([3, 5])
    assert "olts.id IN (3, 5)" in sql
    assert "olts.is_active IS true" in sql
