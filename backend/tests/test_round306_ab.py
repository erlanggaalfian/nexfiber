"""Putaran 306 backend rotasi A (API) + B (lapisan data).

B306-1: direction asing profil kecepatan masih ditebak
"upload" di baca-balik detail (_row_for) dan hapus
(delete_profile) sesudah 304 B3 menutup skema Out, daftar,
dan penjaga update. Profil berdirection asing yang dirujuk
ONU lewat kolom download: onu_count detail salah hitung,
probe hapus melewatkan rujukan aktif download, dan detach
rujukan ter-soft-delete hanya menyentuh kolom upload
sehingga hapus menabrak FK selamanya. Perbaikan: satu
kondisi rujukan bersama (_profile_ref_condition /
_profile_ref_columns): direction asing menilai kedua kolom
di daftar, detail, update, dan hapus.

B306-2: probe cleanup ACS menyaring jobs lewat ekspresi
JSONB payload ->> 'cleanup_device_id' tanpa indeks:
sapuan per jam housekeeping memindai seluruh tabel jobs
per batch keyset. Migrasi e2130a000066 menambah indeks
ekspresi parsial ix_jobs_cleanup_device.

B306-3: LogRow.category masih Literal padahal nilainya
datang dari kolom generated DB: kategori baru dari migrasi
masa depan + rollback kode menjatuhkan daftar Logs dan
Dashboard recent_activity menjadi 500. Category Out kini
str toleran; LogCategory tetap tipe parameter filter.

A306-1: 401 manual (token kedaluwarsa/dicabut, SSE token
tidak sah) tidak membawa WWW-Authenticate sedangkan 401
bawaan OAuth2 (token absen) membawanya. Handler
StarletteHTTPException kini menambahkan header itu pada
401 tanpa mengubah badan dan header lain (Allow 405).

A306-2: offset log per ONU satu-satunya offset router
tanpa plafon atas; kini le=1_000_000 sama dengan gerbang
service require_offset.

A306-3: lokasi OLT menolak NUL dengan pesan panjang yang
salah dan karakter kontrol lain lolos; kini gerbang
kontrol yang sama dengan lokasi splitter.
"""

from types import SimpleNamespace

import pytest


def _profile(direction="both"):
    return SimpleNamespace(id=7, direction=direction)


# ---------------------------------------------------------------- B306-1

def test_b306_1_kondisi_rujukan_direction_asing_kedua_kolom():
    from app.models.onu import Onu
    from app.services.speed_profile_service import (
        _profile_ref_columns, _profile_ref_condition)

    sql_asing = str(_profile_ref_condition(_profile("both")))
    assert "download_speed_profile_id" in sql_asing
    assert "upload_speed_profile_id" in sql_asing
    assert " OR " in sql_asing

    sql_dl = str(_profile_ref_condition(_profile("download")))
    assert "download_speed_profile_id" in sql_dl
    assert "upload_speed_profile_id" not in sql_dl

    sql_ul = str(_profile_ref_condition(_profile("upload")))
    assert "upload_speed_profile_id" in sql_ul
    assert "download_speed_profile_id" not in sql_ul

    assert _profile_ref_columns(_profile("both")) == (
        Onu.download_speed_profile_id, Onu.upload_speed_profile_id)
    assert _profile_ref_columns(_profile("download")) == (
        Onu.download_speed_profile_id,)
    assert _profile_ref_columns(_profile("upload")) == (
        Onu.upload_speed_profile_id,)


def test_b306_1_stmt_daftar_direction_asing_jumlah_kedua_kolom():
    from sqlalchemy.dialects import postgresql

    from app.services.speed_profile_service import _profiles_stmt

    stmt = _profiles_stmt(None, None, True)
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    # Cabang ELSE hitungan daftar menjumlah kedua arah untuk
    # direction asing, bukan 0 dan bukan ember upload saja.
    assert "CASE WHEN" in sql
    assert "download_speed_profile_id" in sql
    assert "upload_speed_profile_id" in sql
    assert "+ coalesce" in sql or "+coalesce" in sql.replace(" ", "")


@pytest.mark.asyncio
async def test_b306_1_hapus_direction_asing_detach_kedua_kolom(monkeypatch):
    from app.services import speed_profile_service as sps

    profile = SimpleNamespace(
        id=7, name="PAKET20", direction="both", olt_id=None)
    user = SimpleNamespace(id=1, role="superadmin")
    detached_cols = []
    statements = []

    class _Result:
        def first(self):
            return None

    class _Db:
        async def scalar(self, stmt, *_a, **_kw):
            statements.append(str(stmt))
            return None  # tidak ada rujukan aktif

        async def execute(self, stmt, *_a, **_kw):
            statements.append(str(stmt))
            return _Result()

        async def delete(self, obj):
            statements.append("DELETE")

        async def commit(self):
            statements.append("COMMIT")

        async def rollback(self):
            statements.append("ROLLBACK")

    async def _fake_get(db, profile_id, user_, **_kw):
        return profile

    async def _fake_preset_refs(db, profile_, name):
        return []

    async def _fake_detach(db, column, value):
        detached_cols.append(column.key)
        return 1

    async def _fake_log(db, **_kw):
        return None

    monkeypatch.setattr(sps, "_get", _fake_get)
    monkeypatch.setattr(sps, "_preset_refs", _fake_preset_refs)
    monkeypatch.setattr(
        sps.master_data_repo, "detach_deleted_onu_refs", _fake_detach)
    monkeypatch.setattr(sps, "log_activity", _fake_log)
    monkeypatch.setattr(sps, "require_manager", lambda u: None)
    monkeypatch.setattr(sps, "_require_global_write", lambda olt, u: None)

    await sps.delete_profile(_Db(), 7, user)

    # Probe rujukan aktif menilai kedua kolom (OR), dan
    # detach rujukan ter-soft-delete menyentuh kedua kolom:
    # bentuk lama hanya kolom upload.
    assert any(
        "download_speed_profile_id" in s
        and "upload_speed_profile_id" in s for s in statements)
    assert detached_cols == [
        "download_speed_profile_id", "upload_speed_profile_id"]
    assert "COMMIT" in statements


# ---------------------------------------------------------------- B306-2

def test_b306_2_indeks_cleanup_device_di_model_dan_migrasi():
    import pathlib

    from app.models.job import Job

    idx = {i.name: i for i in Job.__table__.indexes}
    assert "ix_jobs_cleanup_device" in idx
    index = idx["ix_jobs_cleanup_device"]
    expr_sql = str(index.expressions[0])
    assert "cleanup_device_id" in expr_sql
    assert "tr069_delete_device" in str(index.dialect_options[
        "postgresql"]["where"])
    assert list(index.dialect_options["postgresql"]["include"]) == [
        "status", "finished_at"]

    import re

    versions = pathlib.Path(__file__).resolve().parents[1]\
        / "alembic" / "versions"
    revisions = {}
    downs = set()
    for path in versions.glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=]*=\s*"([^"]+)"', text, re.M)
        down = re.search(
            r'^down_revision\s*(?::[^\n=]*)?=\s*(?:"([^"]+)"|None|\(([^)]*)\))',
            text, re.M)
        if rev:
            single = down.group(1) if down else None
            revisions[rev.group(1)] = single
            if single:
                downs.add(single)
            if down and down.group(2):
                downs.update(re.findall(r'"([^"]+)"', down.group(2)))
    heads = sorted(set(revisions) - downs)
    assert heads == ["e2130a000085"]  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000066"] == "e2130a000065"


# ---------------------------------------------------------------- A306-1

@pytest.mark.asyncio
async def test_a306_1_401_manual_membawa_www_authenticate():
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from app.main import http_exception_handler

    resp = await http_exception_handler(
        None, StarletteHTTPException(401, "Invalid token"))
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"
    assert b"Invalid token" in resp.body

    # Header yang sudah ada (401 bawaan OAuth2) tidak ditimpa,
    # dan 405 mempertahankan Allow tanpa WWW-Authenticate.
    resp = await http_exception_handler(
        None, StarletteHTTPException(
            401, "Not authenticated",
            headers={"WWW-Authenticate": "Bearer"}))
    assert resp.headers["www-authenticate"] == "Bearer"
    resp = await http_exception_handler(
        None, StarletteHTTPException(
            405, "Method Not Allowed", headers={"Allow": "GET"}))
    assert resp.headers["allow"] == "GET"
    assert "www-authenticate" not in resp.headers


# ---------------------------------------------------------------- A306-2

def test_a306_2_offset_log_onu_berplafon():
    import inspect

    from app.routers.onus import logs

    offset_param = inspect.signature(logs).parameters["offset"]
    constraints = [
        getattr(m, "le", None)
        for m in offset_param.default.metadata]
    assert 1_000_000 in constraints


# ---------------------------------------------------------------- A306-3

def test_a306_3_lokasi_olt_kontrol_ditolak_pesan_benar():
    from app.core.exceptions import ValidationAppError
    from app.services.olt_service import _validate_olt_conn_values

    for bad in ("Gedang\x00A", "Gedang\nLantai 2", "Gedang\x01A"):
        with pytest.raises(ValidationAppError) as excinfo:
            _validate_olt_conn_values({"location": bad}, create=False)
        assert "control characters" in str(excinfo.value)

    # Lokasi sah dan kosong tetap lolos.
    _validate_olt_conn_values({"location": "Gedang A"}, create=False)
    _validate_olt_conn_values({"location": None}, create=False)


# ---------------------------------------------------------------- B306-3

def test_b306_3_kategori_log_asing_tidak_menjatuhkan_bacaan():
    from datetime import datetime, timezone

    from app.schemas.activity_log import LogRow

    # Kategori baru dari kolom generated (migrasi masa depan)
    # sesudah rollback kode: baris log tetap terbaca.
    row = LogRow(
        id=1, created_at=datetime.now(timezone.utc), username="admin",
        action="onu.future_action", category="kategori_baru",
        olt_id=None, olt_name=None, onu_id=None, onu_serial=None,
        entity_type="onu", entity_id=None, success=True,
        raw_command=None, raw_output=None)
    assert row.category == "kategori_baru"
