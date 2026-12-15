"""Putaran 505 A/B: kategori Logs tidak boleh bergantung transport.

Reboot ONU lewat CLI OLT tercatat ``onu.reboot`` dan masuk filter
Reboot, tetapi reboot yang sama lewat ACS TR-069 tercatat
``onu.tr069_reboot`` dan jatuh ke kategori Service. Begitu pula
factory reset: jalur job ``onu.restore_factory`` masuk Delete,
sedangkan ``onu.tr069_factory_reset`` dan penghapusan record ACS
``onu.tr069_delete_device`` jatuh ke Service. Operator yang
menyaring Logs per Reboot/Delete kehilangan baris TR-069 itu.

Definisi kategori hidup di dua tempat yang wajib cermin persis:
``category_of`` Python dan ekspresi kolom generated
``CATEGORY_CASE_SQL``. Tes ini mengunci keduanya, termasuk lewat
kolom generated SQLite seperti test_log_category_filter.
"""
from sqlalchemy import create_engine, text

from app.models.activity_log import CATEGORY_CASE_SQL
from app.schemas.activity_log import category_of

EXPECTED = {
    "onu.reboot": "reboot",
    "onu.tr069_reboot": "reboot",
    "onu.restore_factory": "delete",
    "onu.tr069_factory_reset": "delete",
    "onu.tr069_delete_device": "delete",
    # Aksi TR-069 lain tetap Service, bukan ikut terseret.
    "onu.tr069_set_params": "service",
    "onu.tr069_refresh": "service",
    "onu.tr069_push": "service",
}


def test_kategori_tr069_sama_dengan_jalur_cli():
    assert {a: category_of(a) for a in EXPECTED} == EXPECTED


def test_kolom_generated_kategori_tr069():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE activity_logs (action VARCHAR(100), "
            f"category VARCHAR(20) GENERATED ALWAYS AS "
            f"({CATEGORY_CASE_SQL}) STORED)"))
        conn.execute(
            text("INSERT INTO activity_logs (action) VALUES (:a)"),
            [{"a": a} for a in EXPECTED],
        )
        rows = conn.execute(
            text("SELECT action, category FROM activity_logs")).all()
    assert {a: c for a, c in rows} == EXPECTED
