"""Putaran 520 A/B: kategori Logs untuk aksi hapus ber-akhiran _delete.

Penghapusan tunnel VPN tercatat `vpn.tunnel_delete` dan penghapusan
profil TR-069 tercatat `tr069.profile_delete`; keduanya tidak
berakhiran `.delete` sehingga jatuh ke kategori service dan hilang
dari filter Delete halaman Logs, padahal semua penghapusan lain
(`*.delete`, factory reset, hapus record ACS putaran 505) masuk
Delete. Kategori menilai operasinya, bukan ejaan namanya: akhiran
`_delete` adalah penghapusan yang sama.
"""
import re
from pathlib import Path

from sqlalchemy import create_engine, text

from app.models.activity_log import CATEGORY_CASE_SQL
from app.schemas.activity_log import category_of

ACTIONS = [
    "vpn.tunnel_delete", "tr069.profile_delete",
    # Penjaga: bukan penghapusan, tidak boleh ikut Delete.
    "onu.delete_reason", "vlan.delete_requested", "onu.deletex",
    "vpn.tunnel_create", "tr069.profile_update", "delete",
    # Yang sudah benar sebelumnya tidak berubah.
    "onu.delete", "olt.delete", "onu.tr069_delete_device",
    "onu.tr069_reboot", "user.login", "olt.create",
]


def test_underscore_delete_actions_are_delete_category():
    assert category_of("vpn.tunnel_delete") == "delete"
    assert category_of("tr069.profile_delete") == "delete"


def test_non_delete_suffixes_stay_service():
    assert category_of("onu.delete_reason") == "service"
    assert category_of("vlan.delete_requested") == "service"
    assert category_of("onu.deletex") == "service"
    assert category_of("vpn.tunnel_create") == "service"
    assert category_of("tr069.profile_update") == "service"
    assert category_of("delete") == "service"


def test_generated_category_sql_matches_category_of():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE activity_logs (action VARCHAR(100), "
            f"category VARCHAR(20) GENERATED ALWAYS AS "
            f"({CATEGORY_CASE_SQL}) STORED)"))
        conn.execute(
            text("INSERT INTO activity_logs (action) VALUES (:a)"),
            [{"a": a} for a in ACTIONS])
        rows = conn.execute(
            text("SELECT action, category FROM activity_logs")).all()
    assert {a: c for a, c in rows} == {a: category_of(a) for a in ACTIONS}
    assert dict(rows)["vpn.tunnel_delete"] == "delete"
    assert dict(rows)["tr069.profile_delete"] == "delete"


def test_single_alembic_head_is_round520_migration():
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
