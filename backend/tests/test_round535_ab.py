"""Putaran 535 A/B: kategori Logs menilai operasi reboot/factory-reset
pada semua ejaan nama aksinya.

Kategori menilai operasi, bukan transport/ejaan (putaran 505/520),
tetapi tiga nama aksi reboot/factory-reset masih jatuh ke service/olt:
reboot massal satu PON tercatat `olt.pon_reboot_onus` (kategori olt,
hilang dari filter Reboot), dan aksi langsung Detail ONU tercatat
`onu.action.reboot` / `onu.action.restore-factory` (kategori service,
hilang dari filter Reboot/Delete) padahal `onu.reboot`,
`onu.tr069_reboot`, `onu.restore_factory`, dan
`onu.tr069_factory_reset` masuk Reboot/Delete. Baris intent dan aksi
OLT/service lain tidak berubah.
"""
import re
from pathlib import Path

from sqlalchemy import create_engine, text

from app.models.activity_log import CATEGORY_CASE_SQL
from app.schemas.activity_log import category_of

EXPECTED = {
    "olt.pon_reboot_onus": "reboot",
    "onu.action.reboot": "reboot",
    "onu.action.restore-factory": "delete",
    # Penjaga: intent bukan operasi, aksi lain tidak ikut berpindah.
    "onu.action.reboot.intent": "service",
    "onu.action.restore-factory.intent": "service",
    "onu.action.wifi-port": "service",
    "olt.create": "olt",
    "olt.sync_all": "olt",
    "olt.pon_admin": "olt",
    # Yang sudah benar sebelumnya tidak berubah.
    "onu.reboot": "reboot",
    "onu.tr069_reboot": "reboot",
    "onu.restore_factory": "delete",
    "onu.tr069_factory_reset": "delete",
    "onu.action.delete": "delete",
    "vpn.tunnel_delete": "delete",
    "user.login": "login",
}


def test_reboot_and_factory_reset_actions_match_operation_category():
    assert category_of("olt.pon_reboot_onus") == "reboot"
    assert category_of("onu.action.reboot") == "reboot"
    assert category_of("onu.action.restore-factory") == "delete"


def test_intent_and_other_actions_keep_category():
    for action, category in EXPECTED.items():
        assert category_of(action) == category, action


def test_generated_category_sql_matches_category_of():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE activity_logs (action VARCHAR(100), "
            "category VARCHAR(20) GENERATED ALWAYS AS "
            f"({CATEGORY_CASE_SQL}) STORED)"))
        conn.execute(
            text("INSERT INTO activity_logs (action) VALUES (:a)"),
            [{"a": a} for a in EXPECTED])
        rows = conn.execute(
            text("SELECT action, category FROM activity_logs")).all()
    assert dict(rows) == EXPECTED


def test_single_alembic_head_is_round535_migration():
    versions = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        src = path.read_text()
        rev = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', src, re.M)
        down = re.search(r'^down_revision[^\n=]*=\s*"([^"]+)"', src, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
