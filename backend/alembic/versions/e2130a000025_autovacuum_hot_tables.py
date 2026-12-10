"""Autovacuum rapat pada tabel panas jalur index-only (putaran 117 E).

Jalur panas Graph Data, Dashboard, Logs, dan daftar job dirancang
index-only (indeks INCLUDE membawa kolom yang dibaca), tetapi
index-only scan hanya benar-benar tanpa heap selama visibility
map halaman terjaga. Tabel histori/rollup/onus/jobs/activity_logs
ditulis terus-menerus (sampel semenit, refresh rollup 15 menit,
sinkron status), sedangkan autovacuum bawaan (scale factor 0,2)
jarang jalan pada tabel jutaan baris: terukur produksi
2026-12-07, scan rollup 24 jam membayar 89.616 heap fetches dari
99.831 baris dan scan histori mentah 510 ribu dari 635 ribu
baris, sehingga seri 1d menjawab 8-25 detik di bawah beban
worker. Storage parameter per tabel di bawah membuat vacuum
(juga vacuum pemicu-insert yang menetapkan all-visible pada
tabel append) berjalan jauh lebih sering pada tabel-tabel itu
saja, tanpa mengubah perilaku tabel lain.

Revision ID: e2130a000025
Revises: e2130a000024
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000025"
down_revision: Union[str, None] = "e2130a000024"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = (
    "onu_signal_history",
    "onu_traffic_history",
    "onu_graph_rollup",
    "onus",
    "jobs",
    "activity_logs",
)

_PARAMS = (
    "autovacuum_vacuum_scale_factor = 0.02, "
    "autovacuum_vacuum_threshold = 500, "
    "autovacuum_vacuum_insert_scale_factor = 0.02, "
    "autovacuum_vacuum_insert_threshold = 500, "
    "autovacuum_analyze_scale_factor = 0.02, "
    "autovacuum_analyze_threshold = 500"
)

_PARAM_NAMES = (
    "autovacuum_vacuum_scale_factor, autovacuum_vacuum_threshold, "
    "autovacuum_vacuum_insert_scale_factor, "
    "autovacuum_vacuum_insert_threshold, "
    "autovacuum_analyze_scale_factor, autovacuum_analyze_threshold"
)


def _targets() -> list[str]:
    """Tabel sasaran nyata: partisi untuk tabel terpartisi.

    activity_logs terpartisi RANGE per bulan (relkind 'p'); induk
    terpartisi menolak parameter autovacuum ("unrecognized
    parameter", terbukti deploy 2026-12-07 03:24 WIB) karena
    vacuum berjalan per partisi. Partisi baru yang dibuat
    scheduler sesudah migrasi ini memasang parameter yang sama
    saat dibuat (worker/schedules.py).
    """
    from sqlalchemy import text

    bind = op.get_bind()
    targets: list[str] = []
    for table in _TABLES:
        kind = bind.execute(
            text("SELECT relkind::text FROM pg_class WHERE relname = :t"),
            {"t": table},
        ).scalar()
        if isinstance(kind, bytes):
            kind = kind.decode()
        if kind == "p":
            parts = bind.execute(
                text(
                    "SELECT inhrelid::regclass::text FROM pg_inherits "
                    "WHERE inhparent = (SELECT oid FROM pg_class "
                    "WHERE relname = :t)"
                ),
                {"t": table},
            ).scalars()
            targets.extend(parts)
        elif kind is not None:
            targets.append(table)
    return targets


def upgrade() -> None:
    for target in _targets():
        op.execute(f"ALTER TABLE {target} SET ({_PARAMS})")


def downgrade() -> None:
    for target in _targets():
        op.execute(f"ALTER TABLE {target} RESET ({_PARAM_NAMES})")
