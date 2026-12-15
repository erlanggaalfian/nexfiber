"""Putaran 364 E/F: baris OLT dashboard/daftar dan Detail OLT
divalidasi sekali, bukan OltOut lalu model_dump lalu OltRow/OltDetail.

Bentuk lama menjalankan seluruh validator OltOut dua kali per baris
pada tiap polling dashboard (60 detik) dan muat OLT Management,
termasuk redact_secrets atas last_error warisan. Hasilnya identik:
validator yang sama tetap berjalan satu kali pada skema turunan.
"""

from ipaddress import IPv4Address
from types import SimpleNamespace

import pytest

from app.drivers import errors as driver_errors
from app.models.user import User
from app.services import olt_service


def _olt():
    return SimpleNamespace(
        id=1, name="OLT-1", host=IPv4Address("10.0.0.1"), vendor="zte",
        model="C320", firmware_version=None, cli_protocol="ssh",
        cli_port=22, cli_username="admin", snmp_port=161,
        snmp_version="2c", pon_port_count=16, max_onu_per_port=128,
        location=None, status="online", last_sync_at=None,
        health_cli_at=None, health_snmp_at=None,
        last_error="timeout password=secret123", is_active=True,
        owner_id=1, cpu_pct=10.0, ram_pct=20.0, temperature_c=40.0,
        uptime_seconds=3600, software_version=None, sys_name=None,
        sys_location=None, cards=[], uplink_ports=[],
    )


def _counting_redact(monkeypatch):
    calls = []
    original = driver_errors.redact_secrets

    def counting(text):
        calls.append(text)
        return original(text)

    monkeypatch.setattr(driver_errors, "redact_secrets", counting)
    return calls


@pytest.mark.asyncio
async def test_rows_out_redacts_last_error_once_per_row(monkeypatch):
    calls = _counting_redact(monkeypatch)

    async def fake_access_map(db, olt_ids):
        return {1: [2]}

    monkeypatch.setattr(olt_service.olt_repo, "access_map",
                        fake_access_map)
    user = User(id=1, username="root", full_name="Root",
                role="superadmin")
    rows = await olt_service._rows_out(
        object(), user, [(_olt(), "Pemilik", 100, 90, 1)])
    assert len(calls) == 1
    row = rows[0]
    assert row.host == "10.0.0.1"
    assert row.cli_username == "********"
    assert "secret123" not in row.last_error
    assert row.owner_name == "Pemilik"
    assert row.access_user_ids == [2]
    assert (row.onu_count, row.onu_online, row.onu_los) == (100, 90, 1)
    assert (row.cpu_pct, row.ram_pct, row.temperature_c) == (
        10.0, 20.0, 40.0)


@pytest.mark.asyncio
async def test_get_detail_redacts_last_error_once(monkeypatch):
    calls = _counting_redact(monkeypatch)
    olt = _olt()

    async def fake_found(db, olt_id, scope):
        # Daftar akses ikut baris pertama sejak putaran 525.
        return olt, "Pemilik", [2]

    async def fake_pon(db, olt_id):
        return [], {"online": 90, "los": 1}

    monkeypatch.setattr(olt_service.olt_repo, "get_active_with_owner",
                        fake_found)
    monkeypatch.setattr(olt_service.olt_repo, "pon_ports_with_status",
                        fake_pon)
    user = User(id=1, username="root", full_name="Root",
                role="superadmin")
    detail = await olt_service.get_detail(object(), 1, user)
    assert len(calls) == 1
    assert detail.host == "10.0.0.1"
    assert detail.cli_username == "********"
    assert "secret123" not in detail.last_error
    assert detail.onu_count == 91
    assert detail.access_user_ids == [2]
