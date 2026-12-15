"""Putaran 300 backend A/B.

A300-1: ringkasan admin_state massal Configured
(POST /api/onus/bulk/state-summary) menilai arah set_state dari
keadaan hidup seluruh pilihan ber-scope, bukan baris halaman
tampil; missing menyatukan tidak-ada/terhapus/di-luar-scope.
A300-2: bacaan user per id (GET /api/users/{id}) ber-scope:
baris terhapus/di luar scope 404, peran user 403 di service.
B300-1: migrasi e2130a000004 tidak putus di Postgres tanpa
pg_trgm (penjaga ekstensi seperti d1820b000002/e2130a000015).
Paku tiga bug 2026-12-02.
"""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.models.onu import OnuStatus
from app.repositories.onu_repo import ATTENTION_DOWN_STATUSES, EnqueueTarget
from app.schemas.onu import OnuRow
from app.services import graph_data_service, onu_service, user_service


def _target(serial, admin_state):
    return EnqueueTarget(
        id=1, olt_id=1, pon_port_id=1, onu_index=1,
        config_state="success", vlan_id=None, serial_number=serial,
        admin_state=admin_state)


def _patch_resolve(monkeypatch, targets, ambiguous=()):
    async def fake(db, serials, user):
        return ({s: t for s, t in targets.items() if s in serials},
                {s for s in ambiguous if s in serials})

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", fake)


_ACTOR = SimpleNamespace(id=1, role="admin", admin_id=None)


@pytest.mark.asyncio
async def test_a300_1_summary_counts_live_states(monkeypatch):
    _patch_resolve(monkeypatch, {
        "ZTEG00000001": _target("ZTEG00000001", "disabled"),
        "ZTEG00000002": _target("ZTEG00000002", "enabled"),
        "ZTEG00000003": _target("ZTEG00000003", None),
    }, ambiguous={"ZTEG00000004"})
    out = await onu_service.bulk_state_summary(
        None,
        ["zteg00000001", " ZTEG00000002 ", "ZTEG00000003",
         "ZTEG00000004", "ZTEG00000005", "ZTEG00000001"],
        _ACTOR)
    assert out == {"total": 5, "enabled": 1, "disabled": 1, "unknown": 1,
                   "ambiguous": 1, "missing": 1, "all_disabled": False}


@pytest.mark.asyncio
async def test_a300_1_all_disabled_only_when_every_pick_disabled(monkeypatch):
    _patch_resolve(monkeypatch, {
        "ZTEG00000001": _target("ZTEG00000001", "disabled"),
        "ZTEG00000002": _target("ZTEG00000002", "disabled"),
    })
    out = await onu_service.bulk_state_summary(
        None, ["ZTEG00000001", "ZTEG00000002"], _ACTOR)
    assert out["all_disabled"] is True
    # Satu serial hilang (terhapus tenant sendiri pun) membatalkan
    # arah Enable: pilihan tidak utuh lagi.
    out = await onu_service.bulk_state_summary(
        None, ["ZTEG00000001", "ZTEG00000009"], _ACTOR)
    assert out["all_disabled"] is False and out["missing"] == 1


@pytest.mark.asyncio
async def test_a300_1_summary_shape_gates(monkeypatch):
    _patch_resolve(monkeypatch, {})
    with pytest.raises(ValidationAppError):
        await onu_service.bulk_state_summary(None, "ZTEG00000001", _ACTOR)
    with pytest.raises(ValidationAppError):
        await onu_service.bulk_state_summary(None, [], _ACTOR)
    with pytest.raises(ValidationAppError):
        await onu_service.bulk_state_summary(
            None, ["ZTEG%08d" % i for i in range(201)], _ACTOR)
    with pytest.raises(ValidationAppError):
        await onu_service.bulk_state_summary(None, ["   "], _ACTOR)
    with pytest.raises(ValidationAppError):
        await onu_service.bulk_state_summary(None, [123], _ACTOR)


@pytest.mark.asyncio
async def test_a300_2_get_user_scoped_404_and_role_gate(monkeypatch):
    async def gone(db, user_id, viewer):
        return None

    monkeypatch.setattr(user_service.user_repo, "get_visible", gone)
    manager = SimpleNamespace(id=1, role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await user_service.get_user(None, 42, manager)
    plain = SimpleNamespace(id=2, role="user", admin_id=1)
    with pytest.raises(ForbiddenError):
        await user_service.get_user(None, 42, plain)


@pytest.mark.asyncio
async def test_a300_2_get_user_returns_row(monkeypatch):
    row_user = SimpleNamespace(
        id=42, username="budi", full_name="Budi", role="user",
        admin_id=1, is_active=True, must_change_password=False,
        last_login_at=None,
        created_at=__import__("datetime").datetime(2026, 12, 11))

    async def alive(db, user_id, viewer):
        return (row_user, "admin", 0)

    monkeypatch.setattr(user_service.user_repo, "get_visible", alive)
    manager = SimpleNamespace(id=1, role="admin", admin_id=None)
    out = await user_service.get_user(None, 42, manager)
    assert out.id == 42 and out.username == "budi"
    assert out.admin_username == "admin"


def test_b300_1_migration_004_guards_pg_trgm():
    path = (Path(__file__).resolve().parent.parent / "alembic" / "versions"
            / "e2130a000004_master_name_per_olt_trgm_partial.py")
    source = path.read_text()
    assert "pg_extension WHERE extname = 'pg_trgm'" in source
    assert 'revision = "e2130a000004"' in source


def test_pin_2026_12_02_attention_statuses_are_enum_values():
    assert set(ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)


def test_pin_2026_12_02_rx_power_is_number_not_decimal_string():
    base = {name: None for name in OnuRow.model_fields}
    base.update({
        "id": 1, "serial_number": "HWTC00000001", "olt_id": 1,
        "olt_name": "OLT", "slot": 1, "port": 1, "status": "online",
        "config_state": "configured",
        "rx_power_dbm": Decimal("-24.70"),
    })
    dumped = OnuRow.model_validate(base).model_dump(mode="json")
    assert dumped["rx_power_dbm"] == -24.7
    assert isinstance(dumped["rx_power_dbm"], float)


def test_pin_2026_12_02_date_bin_interval_is_timedelta():
    assert isinstance(graph_data_service.ROLLUP_BUCKET, timedelta)


# --- A300-3: token sertifikat VPN tidak bocor ke log akses -----

def test_a300_3_vpn_cert_token_redacted_all_shapes():
    from app.core.log_redaction import redact_path_with_query

    tok = "a" * 64
    cases = [
        f"/api/vpn-cert/mikrotik-1.crt/{tok}",
        f"/api/vpn-cert/mikrotik-1.crt/{tok}/",
        f"/api/vpn-cert/{tok}",
        f"/api/vpn-cert/mikrotik-1.key/{tok}/extra",
        f"/api/vpn-cert/mikrotik-1.crt/{tok}?token={tok}",
    ]
    for path in cases:
        out = redact_path_with_query(path)
        assert tok not in out, (path, out)
    assert redact_path_with_query(
        f"/api/vpn-cert/mikrotik-1.crt/{tok}"
    ) == "/api/vpn-cert/mikrotik-1.crt/[REDACTED]"


# --- A300-4: confirm server aksi destruktif satuan -------------

@pytest.mark.asyncio
async def test_a300_4_delete_onu_requires_confirm(monkeypatch):
    onu = SimpleNamespace(id=7, olt_id=3, config_state="success")
    enqueued = {}

    async def fake_states(db, ids):
        return {3: SimpleNamespace(is_active=True, deleted_at=None)}

    async def fake_gate(db, onu_, job_type):
        return None

    async def fake_validate(db, onu_, job_type, payload):
        return None

    async def fake_enqueue(db, job_type, **kw):
        enqueued["job_type"] = job_type
        return SimpleNamespace(id=99)

    class _Db:
        async def commit(self):
            return None

    monkeypatch.setattr(onu_service, "_olt_states", fake_states)
    monkeypatch.setattr(onu_service, "_check_onu_job_gate", fake_gate)
    monkeypatch.setattr(onu_service, "_validate_job_payload", fake_validate)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(onu_service, "_require_olt_state",
                        lambda states, olt_id: None)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await onu_service._enqueue_for_onu(
            _Db(), onu, "delete_onu", _ACTOR,
            {"reason": None, "details": None})
    assert enqueued == {}
    job_id = await onu_service._enqueue_for_onu(
        _Db(), onu, "delete_onu", _ACTOR,
        {"reason": None, "details": None, "confirm": True})
    assert job_id == 99 and enqueued["job_type"] == "delete_onu"


@pytest.mark.asyncio
async def test_a300_4_tr069_reboot_requires_confirm(monkeypatch):
    from app.services import tr069_service

    async def fake_scoped(db, onu_id, user):
        return SimpleNamespace(id=onu_id)

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await tr069_service.enqueue_action(
            None, 5, "reboot", {}, _ACTOR)


# --- A300-5: probe community menghormati beku tulis ------------

@pytest.mark.asyncio
async def test_a300_5_probe_driver_readonly_when_create_blocked():
    from contextlib import asynccontextmanager

    from app.drivers.zte_c320 import ZteC320Driver

    driver = object.__new__(ZteC320Driver)
    sent = []

    @asynccontextmanager
    async def fake_cli():
        yield object()

    async def fake_read(cli):
        return "", None, None

    async def fake_send(cli, commands, persist=False):
        sent.append(commands)
        raise AssertionError("perintah konfigurasi tidak boleh terkirim")

    driver._open_cli = fake_cli
    driver._read_snmp_config = fake_read
    driver._send_config = fake_send
    out = await driver.ensure_snmp_communities(161, "2c", allow_create=False)
    assert out == (None, None, False, False, None)
    assert sent == []
