"""Kategori Logs: kolom generated `category` must be mencerminkan `category_of`
persis, dan filter repo (equality on kolom itu) must be mengembalikan tepat
aksi berkategori tersebut (regression test for bug filter yang
menyembunyikan `onu.action.*`, `onu.read_ip_host`, `graph_data.*`, dll).

Tidak butuh Postgres: ekspresi CASE yang sama (CATEGORY_CASE_SQL) dievaluasi
sebagai kolom generated SQLite in-memory. LIKE SQLite is not peka huruf untuk
ASCII, tetapi semua action konstanta huruf kecil; paritas di Postgres nyata
dikunci tes putaran 43 (test_round43_ab.py).
"""
from sqlalchemy import create_engine, select, text

from app.models.activity_log import CATEGORY_CASE_SQL, ActivityLog
from app.repositories.activity_log_repo import _category_condition
from app.schemas.activity_log import category_of

ACTIONS = [
    "onu.authorize", "onu.reboot", "onu.delete", "onu.restore_factory",
    "onu.action.speed-profile", "onu.action.replace-sn", "onu.read_ip_host",
    "onu.update_info", "onu.read_status", "onu.apply_speed_profile",
    "olt.create", "olt.push_port_config", "olt.sync_all", "olt.delete",
    "user.create", "user.delete", "user.login", "graph_data.delete",
    "graph_data.set_retention", "vlan.create", "speed_profile.create",
    # Tepi: aksi tanpa titik dan akhiran mirip .delete.
    "olt", "user", "onu", "delete", "x.delete", "onu.deletex",
]


def _engine_with_actions():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE activity_logs (action VARCHAR(100), "
            f"category VARCHAR(20) GENERATED ALWAYS AS ({CATEGORY_CASE_SQL}) STORED)"))
        conn.execute(
            text("INSERT INTO activity_logs (action) VALUES (:a)"),
            [{"a": a} for a in ACTIONS],
        )
    return engine


def test_generated_category_matches_category_of():
    engine = _engine_with_actions()
    with engine.begin() as conn:
        rows = conn.execute(
            text("SELECT action, category FROM activity_logs")).all()
    assert {a: c for a, c in rows} == {a: category_of(a) for a in ACTIONS}


def test_category_filter_matches_category_of():
    engine = _engine_with_actions()
    for category in ("authorize", "reboot", "delete", "olt", "user",
                     "login", "service"):
        with engine.begin() as conn:
            got = set(conn.execute(
                select(ActivityLog.action).where(_category_condition(category))
            ).scalars().all())
        expected = {a for a in ACTIONS if category_of(a) == category}
        assert got == expected, f"{category}: got {got}, expected {expected}"
