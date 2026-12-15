"""Putaran 12 (2026-12-04 09:10): ketahanan format R6, masking R9,
konsistensi 501 R10, kinerja E, dan sisa D24.

Tema: keluaran device rusak is not boleh menggagalkan job yang sama
setiap siklus; cakupan menjawab 404 sebelum 501; pratinjau hapus graph
tidak memindai rentang dua kali.
"""
from types import SimpleNamespace

import pytest

from app.drivers import zte_c320 as z
from app.drivers.errors import redact_secrets
from app.drivers.transport.output import cap_output


# --- R6-1/R6-2: token angka aneh dan keluaran None ---------------------------

def test_cap_output_none_becomes_empty_string():
    assert cap_output(None) == ""
    assert cap_output("a\r\nb") == "a\nb"
    assert cap_output("x" * 10) == "x" * 10


def test_position_key_rejects_giant_and_unicode_tokens():
    assert z._position_key("1", "4", "11") == (1, 4, 11)
    assert z._position_key("9" * 5000, "4", "11") is None
    assert z._position_key("١", "4", "11") is None  # digit Arab bukan ASCII
    assert z._position_key("1", "4", "999") is None  # di luar jangkauan


def test_parse_onu_state_skips_giant_position_row():
    out = (
        "1/4/11:1 enable x working\n"
        f"1/4/99{'9' * 4000}:2 enable x working\n"
    )
    rows = z._parse_onu_state(out)
    assert [(r.slot, r.port, r.onu_id) for r in rows] == [(4, 11, 1)]


def test_parse_traffic_profiles_skips_invalid_names_and_shadow_keyword():
    out = (
        "profile tcont PROFIL-5M maximum 5120\n"
        "profile traffic maximum pir 10240\n"  # nama profil = kata kunci
        f"profile tcont {'X' * 200} maximum 5120\n"  # nama tak sah: dilewati
        "profile traffic PROFIL-10M pir 10240\n"
    )
    profiles = z._parse_traffic_profiles(out)
    by_name = {(p.name, p.direction): p.kbps for p in profiles}
    assert by_name[("PROFIL-5M", "upload")] == 5120
    assert by_name[("maximum", "download")] == 10240
    assert by_name[("PROFIL-10M", "download")] == 10240
    assert len(profiles) == 3


def test_parse_cards_dedupes_slot_and_caps_tokens():
    out = (
        "1 1 3 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"
        "1 1 3 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"  # slot sama: dilewati
        f"1 1 4 {'Y' * 60} GTGH 16 V1.0 V2.0 INSERVICE\n"  # cfg_type raksasa
    )
    cards = z._parse_cards(out)
    assert [c.slot for c in cards] == [3]
    assert cards[0].real_type == "GTGH"


def test_duration_seconds_giant_tokens_return_none():
    assert z._duration_seconds("1:02:03") == 3723
    assert z._duration_seconds(f"{'9' * 3000}:00:00") is None
    assert z._duration_seconds("١:00:00") is None


def test_phase_state_float_overflow_is_unknown():
    assert z.phase_state_to_status(float("inf")) == "unknown"
    assert z.phase_state_to_status(3) != "unknown"


async def test_snmp_uptime_rejects_above_uint32():
    driver = z.ZteC320Driver.__new__(z.ZteC320Driver)

    async def _ticks():
        return 9_999_999_999.0

    driver._snmp_first_float = lambda oid, **_kw: _ticks()
    assert await driver._snmp_uptime_seconds() is None


# --- R9: redaksi JSON dan scrub sensitif -------------------------------------

def test_redact_secrets_covers_json_shape():
    text = '{"password": "rahasia123", "community": "publik"}'
    out = redact_secrets(text)
    assert "rahasia123" not in out
    assert "publik" not in out
    assert "REDACTED" in out


def test_scrub_query_filters_rows_still_holding_sensitive_keys():
    """SQL scrub must be menyaring has_key: tanpa itu batch pertama yang
    sudah bersih menghentikan loop dan baris berikutnya is not pernah
    di-scrub (R9-2)."""
    import inspect

    from app.services import housekeeping_service

    src = inspect.getsource(housekeeping_service.scrub_sensitive_job_results)
    assert "has_key" in src
    assert housekeeping_service.SENSITIVE_SCRUB_AFTER_HOURS == 1


# --- R10-3: cakupan 404 sebelum 501 ------------------------------------------

async def test_run_action_out_of_scope_404_before_501(monkeypatch):
    from app.core.exceptions import NotFoundError
    from app.services import onu_action_service

    async def _missing(db, onu_id, user):
        raise NotFoundError("ONU 5 not found")

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _missing)
    with pytest.raises(NotFoundError):
        await onu_action_service.run_action(
            SimpleNamespace(), 5, "iptv", {}, SimpleNamespace(role="admin"))


async def test_enqueue_restore_factory_out_of_scope_404_before_501(monkeypatch):
    from app.core.exceptions import NotFoundError
    from app.services import onu_service

    async def _missing(db, serials, user):
        # Seam resolusi ramping putaran 54: serial di luar scope
        # tidak ter-resolusi, enqueue menjawab 404 sebelum 501.
        return {}, set()

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", _missing)
    with pytest.raises(NotFoundError):
        await onu_service.enqueue_onu_job(
            SimpleNamespace(), "FHTT00000000", "restore_factory",
            SimpleNamespace(role="admin"))


# --- E5: pratinjau hapus graph satu pindaian ---------------------------------

async def test_preview_delete_counts_derive_from_by_olt(monkeypatch):
    from datetime import date

    from app.schemas.graph_data import GraphDeleteByOlt
    from app.services import graph_data_service

    async def _fake_by_olt(db, kinds, start, end, onu_ids):
        return [
            GraphDeleteByOlt(olt_id=1, olt_name="WNG",
                             deleted={"signal": 10, "traffic": 4}, total=14),
            GraphDeleteByOlt(olt_id=2, olt_name="SOC",
                             deleted={"signal": 5}, total=5),
        ]

    async def _fake_ids(db, user, olt_id, serial, include_deleted=False):
        return None

    monkeypatch.setattr(graph_data_service, "_by_olt", _fake_by_olt)
    monkeypatch.setattr(graph_data_service, "_onu_ids", _fake_ids)
    body = SimpleNamespace(
        date_from=date(2026, 11, 1), date_to=date(2026, 11, 30),
        olt_id=None, onu_serial=None, kinds=["signal", "traffic"])
    result = await graph_data_service.preview_delete(
        SimpleNamespace(), body, SimpleNamespace(role="admin"))
    assert result.deleted == {"signal": 15, "traffic": 4}
    assert result.total == 19
    assert len(result.by_olt) == 2


# --- B: cast CASE bersarang tidak meledak pada settings non-numerik ----------

def test_olt_warn_expr_casts_only_inside_regex_branch():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.orm import aliased

    from app.models.olt import Olt
    from app.repositories.onu_repo import _olt_warn_expr

    sql = str(_olt_warn_expr(aliased(Olt)).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    # Cast berada di dalam cabang CASE yang regex-nya lolos; tidak ada
    # cast yang berdiri sebagai operand AND bersama regex.
    assert "CASE WHEN" in sql
    assert "CAST" in sql
    assert "AND CAST" not in sql.replace("\n", " ")


# --- D24 sisa: kartu JSONB rusak dilewati, nama tipe dipotong konsisten ------

def test_cards_out_skips_invalid_cards():
    from app.services.olt_service import _cards_out

    cards = _cards_out(7, [
        {"slot": 3, "cfg_type": "GTGH", "port_count": 16},
        {"slot": "bukan-angka"},
        "bukan-dict",
        {"slot": 4, "status": "INSERVICE"},
    ])
    assert [c.slot for c in cards] == [3, 4]
    assert _cards_out(7, None) == []
    assert _cards_out(7, {"slot": 1}) == []


async def test_get_or_create_onu_type_truncates_before_lookup():
    """Nama device >100 characters dicari dan disimpan dalam bentuk
    terpotong yang sama, jadi panggilan kedua menemukan barisnya
    alih-alih menabrak indeks unik (D24)."""
    from app.services import master_data_service

    seen: list[str] = []

    class _Db:
        def __init__(self):
            self.added = []

        async def scalar(self, stmt):
            seen.append(str(stmt.compile(
                compile_kwargs={"literal_binds": True})))
            return None

        def begin_nested(self):
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield

            return _ctx()

        def add(self, obj):
            self.added.append(obj)

        async def flush(self):
            pass

        async def rollback(self):
            pass

    long_name = "ONU-type-" + "x" * 200
    db = _Db()
    created = await master_data_service.get_or_create_onu_type(db, long_name)
    assert created is not None
    assert len(created.name) == 100
    assert created.name.lower() in seen[0]  # pencarian memakai bentuk terpotong


def test_merge_profiles_skips_names_that_do_not_fit_columns():
    from app.services.speed_profile_service import merge_profiles

    device = [
        SimpleNamespace(name="5M_UP", direction="upload", kbps=5120),
        # 62 + suffix 3 = 65 > device_profile_id String(64): dilewati.
        SimpleNamespace(name="X" * 62 + "_UP", direction="upload", kbps=5120),
        # 60 + suffix 3 = 63 <= 64: kini muat sesudah kolom dilebarkan
        # dari 50 (putaran 16 A6), jadi ikut masuk.
        SimpleNamespace(name="Y" * 60 + "_UP", direction="upload", kbps=5120),
        SimpleNamespace(name="SMARTOLT-10M_DN", direction="download", kbps=10240),
    ]
    rows = merge_profiles([], device)
    # Putaran 115: batas device_profile_id dinilai pada nama
    # device utuh (62+3=65 tetap dilewati, 60+3=63 tetap masuk),
    # dan nama yang dikembalikan adalah nama utuh itu.
    assert rows == [("5M_UP", "upload", 5120), ("Y" * 60 + "_UP", "upload", 5120),
                    ("SMARTOLT-10M_DN", "download", 10240)]
