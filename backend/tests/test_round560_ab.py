"""Putaran 560 (rotasi A API + B lapisan data).

GET /api/olts/{id}/detail membayar dua statement baca berurutan:
baris OLT ter-scope + nama pemilik + access_user_ids
(get_active_with_owner), lalu baris PON + hitungan ONU per status
(pon_ports_with_status, tanpa saringan scope/deleted_at sendiri).
Tanpa snapshot baca bersama kedua statement membaca snapshot
READ COMMITTED berbeda: OLT yang dihapus/berpindah pemilik/
aksesnya dicabut di antaranya tetap menyajikan hitungan PON/ONU
dan daftar aksesnya dengan 200, dan onu_count/onu_by_status bisa
menilai saat lain dari baris OLT pada respons yang sama. Pola
sekelas detail splitter putaran 559, tetapi di sini statement
kedua adalah GROUP BY multi-baris sehingga perbaikannya snapshot
REPEATABLE READ bersama (core.db.begin_read_snapshot, pola
dashboard/vlan), bukan penggabungan satu statement.
"""

from ipaddress import IPv4Address
from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError, ValidationAppError
from app.services import olt_service


def _olt(owner_id=1):
    return SimpleNamespace(
        id=1, name="OLT-1", host=IPv4Address("10.0.0.1"), vendor="zte",
        model="C320", firmware_version=None, cli_protocol="ssh",
        cli_port=22, cli_username="admin", snmp_port=161,
        snmp_version="2c", pon_port_count=16, max_onu_per_port=128,
        location=None, status="online", last_sync_at=None,
        health_cli_at=None, health_snmp_at=None, last_error=None,
        is_active=True, owner_id=owner_id, cpu_pct=10.0, ram_pct=20.0,
        temperature_c=40.0, uptime_seconds=3600, software_version=None,
        sys_name=None, sys_location=None, cards=[], uplink_ports=[],
    )


class _PgDb:
    """Fake sesi Postgres: mencatat urutan rollback/SET TRANSACTION
    terhadap dua statement repo detail."""

    def __init__(self, events):
        self.events = events
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))
        self.sync_session = object()

    async def rollback(self):
        self.events.append("rollback")

    async def execute(self, stmt):
        sql = str(stmt).upper()
        assert "REPEATABLE READ" in sql and "READ ONLY" in sql
        self.events.append("set_snapshot")


def _patch_repos(monkeypatch, events, *, found=True):
    async def fake_found(db, olt_id, scope):
        events.append("olt_row")
        if not found:
            return None
        return _olt(owner_id=1), "Pemilik", [7, 9]

    async def fake_pon(db, olt_id):
        events.append("pon_rows")
        return [], {"online": 90, "los": 1}

    monkeypatch.setattr(olt_service.olt_repo, "get_active_with_owner",
                        fake_found)
    monkeypatch.setattr(olt_service.olt_repo, "pon_ports_with_status",
                        fake_pon)


@pytest.mark.asyncio
async def test_detail_olt_satu_snapshot_baca(monkeypatch):
    events = []
    _patch_repos(monkeypatch, events)
    owner = SimpleNamespace(id=1, username="owner", full_name="Owner",
                            role="admin", admin_id=None)
    detail = await olt_service.get_detail(_PgDb(events), 1, owner)
    # Snapshot ditetapkan SEBELUM statement pertama: baris OLT
    # ter-scope dan agregat PON/status menilai saat yang sama.
    assert events == ["rollback", "set_snapshot", "olt_row", "pon_rows"]
    assert detail.onu_count == 91
    assert detail.onu_by_status == {"online": 90, "los": 1}
    assert detail.access_user_ids == [7, 9]


@pytest.mark.asyncio
async def test_detail_olt_tidak_ditemukan_tidak_membayar_pon(monkeypatch):
    events = []
    _patch_repos(monkeypatch, events, found=False)
    owner = SimpleNamespace(id=1, username="owner", full_name="Owner",
                            role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await olt_service.get_detail(_PgDb(events), 1, owner)
    assert events == ["rollback", "set_snapshot", "olt_row"]


@pytest.mark.asyncio
async def test_detail_olt_id_tidak_sah_tanpa_snapshot(monkeypatch):
    events = []
    _patch_repos(monkeypatch, events)
    owner = SimpleNamespace(id=1, username="owner", full_name="Owner",
                            role="admin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await olt_service.get_detail(_PgDb(events), "olt-1", owner)
    assert events == []
