"""Putaran 639 backend: SQLSTATE yang sudah diketahui adalah
putusan akhir klasifikasi IntegrityError.

Fallback teks is_unique_violation/is_fk_violation sebelumnya
tetap berjalan walau driver sudah memberi SQLSTATE lain:
pelanggaran CHECK (23514) yang detail baris gagalnya memuat
teks operator "Unique Residence", atau NOT NULL (23502) pada
kolom berawalan unique_, dinilai pelanggaran unik dan handler
global menjawab 409 "data bertentangan" alih-alih 500 tercatat
untuk bug skema/server. Sebaliknya pelanggaran FK (23503)
yang detailnya memuat kata unique dinilai unik lebih dulu
(handler memeriksa unik sebelum FK), dan pelanggaran unik
(23505) atas nilai teks "foreign key ..." dinilai FK.
Fallback teks hanya untuk driver/sesi tanpa SQLSTATE
(SQLite/fake tes), seperti komentar asalnya.
"""

from sqlalchemy.exc import IntegrityError

from app.core.exceptions import is_fk_violation, is_unique_violation


class _PgError(Exception):
    def __init__(self, sqlstate, message):
        super().__init__(message)
        self.sqlstate = sqlstate


class _PgCodeError(Exception):
    def __init__(self, pgcode, message):
        super().__init__(message)
        self.pgcode = pgcode


def _exc(orig):
    return IntegrityError("stmt", None, orig)


def test_check_violation_berkata_unique_bukan_pelanggaran_unik():
    exc = _exc(_PgError(
        "23514",
        'new row for relation "zones" violates check constraint '
        '"ck_zones_latitude" DETAIL: Failing row contains '
        "(1, Unique Residence, -999)"))
    assert not is_unique_violation(exc)
    assert not is_fk_violation(exc)


def test_not_null_kolom_unique_bukan_pelanggaran_unik():
    exc = _exc(_PgError(
        "23502",
        'null value in column "unique_id" of relation "onus" '
        "violates not-null constraint"))
    assert not is_unique_violation(exc)
    assert not is_fk_violation(exc)


def test_fk_berkata_unique_tetap_fk_bukan_unik():
    exc = _exc(_PgError(
        "23503",
        'insert or update on table "onus" violates foreign key '
        'constraint "fk_onus_zone" DETAIL: Key (zone_id)=(7) is '
        "not present in table \"zones\" (unique zone)"))
    assert is_fk_violation(exc)
    assert not is_unique_violation(exc)


def test_unik_bernilai_foreign_key_tetap_unik_bukan_fk():
    exc = _exc(_PgError(
        "23505",
        'duplicate key value violates unique constraint '
        '"uq_zone_owner_name_lower" DETAIL: Key (lower(name))='
        "(foreign key cafe) already exists"))
    assert is_unique_violation(exc)
    assert not is_fk_violation(exc)


def test_pgcode_juga_keputusan_akhir():
    exc = _exc(_PgCodeError(
        "23514", "check constraint failed for unique row"))
    assert not is_unique_violation(exc)
    assert not is_fk_violation(exc)


def test_tanpa_sqlstate_fallback_teks_tetap_jalan():
    # Penjaga: driver tanpa SQLSTATE (SQLite/fake) tetap
    # dikenali dari pesannya, perilaku lama dipertahankan.
    assert is_unique_violation(_exc(Exception(
        "UNIQUE constraint failed: zones.name")))
    assert is_fk_violation(_exc(Exception(
        "FOREIGN KEY constraint failed")))
    assert not is_unique_violation(_exc(Exception("disk I/O error")))
    assert not is_fk_violation(_exc(Exception("disk I/O error")))
