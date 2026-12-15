"""Audit API + lapisan data putaran kedua (2026-12-03).

Satu tes per temuan:
1. Galat validasi Pydantic is not menggemakan Value input (password).
2. Pembatalan job yang kalah balapan dari klaim worker is rejected 409.
3. Stream SSE membaca melewati satu batch 500 perubahan.
4. Serial kembar di dua OLT ditolak; detail per id tetap bisa dibuka.
5. Vendor OLT di luar enum 422; vendor/model tanpa driver 501.
6. Id filter raksasa 422, not DataError 500.
7. Token SSE sekali pakai: konsumsi kedua ditolak.
8. Job selesai membangunkan loop klaim worker.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel, Field, ValidationError

from app.core.exceptions import (
    ConflictError,
    NotSupportedError,
    ValidationAppError,
    format_validation_errors,
)
from app.models.job import Job
from app.models.setting import Setting
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.olt import OltCreate
from app.services import auth_service, job_service, olt_service, onu_service
from app.worker.main import _job_done_callback


# --- 1. gema input pada 422 -------------------------------------------------

class _SecretBody(BaseModel):
    pppoe_password: str = Field(max_length=4)


def test_format_validation_errors_never_echoes_input() -> None:
    with pytest.raises(ValidationError) as caught:
        _SecretBody(pppoe_password="rahasia-pelanggan")
    text = format_validation_errors(caught.value.errors())
    assert "pppoe_password" in text
    assert "rahasia-pelanggan" not in text
    assert "input" not in text


# --- 2. balapan cancel vs klaim worker --------------------------------------

def _manager() -> User:
    return User(id=1, username="uji", full_name="Uji", password_hash="x",
                role="superadmin")


async def test_cancel_loses_race_to_worker_claim(monkeypatch) -> None:
    job = Job(id=9, job_type="reboot_onu", status="pending", olt_id=158,
              onu_id=702, created_by=1)
    monkeypatch.setattr(job_service, "get_job", AsyncMock(return_value=job))
    db = MagicMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    # Worker mengklaim di antara get_job dan UPDATE: rowcount 0.
    db.execute = AsyncMock(return_value=MagicMock(rowcount=0))
    with pytest.raises(ConflictError):
        await job_service.cancel_job(db, 9, MagicMock(), viewer=_manager())
    assert job.status == "pending"  # tidak ditimpa cancelled
    db.rollback.assert_awaited_once()


# --- 3. stream melewati satu batch ------------------------------------------

async def test_changed_since_pages_past_one_batch(monkeypatch) -> None:
    # Seam berubah 1940: fase 1 stream kini _changed_keys (id, updated_at
    # saja, index-only); paginasi keyset melewati satu batch tetap wajib.
    base = datetime(2026, 12, 3, tzinfo=UTC)
    total = job_service._STREAM_BATCH + 7
    # Kunci pertama sesudah `base`: predikat pindaian adalah
    # updated_at > since, dan saringan jendela cache bersama
    # (putaran 324 E) menilai batas yang sama di Python;
    # kunci tepat di `base` tidak pernah dikembalikan SQL
    # nyata.
    keys = [(i, base + timedelta(seconds=i + 1)) for i in range(total)]

    calls = {"n": 0}

    class _Db:
        async def execute(self, stmt):
            calls["n"] += 1
            if calls["n"] == 1:
                return iter(keys[: job_service._STREAM_BATCH])
            return iter(keys[job_service._STREAM_BATCH:])

    class _Session:
        async def __aenter__(self):
            return _Db()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(job_service, "SessionLocal", lambda: _Session())
    out = await job_service._changed_keys(base, None)
    assert [job_id for job_id, _ in out] == list(range(total))
    assert calls["n"] == 2


# --- 4. serial kembar antar-OLT ---------------------------------------------

class _RowsResult:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


async def test_duplicate_serial_across_olts_rejected() -> None:
    db = MagicMock()
    # Baris statement resolusi membawa penanda eksak terakhir
    # (putaran 189): dua kandidat sama-sama eksak = kembar.
    db.execute = AsyncMock(return_value=_RowsResult([("a", 1), ("b", 1)]))
    with pytest.raises(ValidationAppError, match="more than one OLT"):
        await onu_repo.get_row_by_serial(db, "ZTEGC1", None)


async def test_single_serial_still_resolves() -> None:
    db = MagicMock()
    db.execute = AsyncMock(return_value=_RowsResult([("a", 1)]))
    assert await onu_repo.get_row_by_serial(db, "ZTEGC1", None) == ("a",)


# --- 5. vendor/model OLT ------------------------------------------------------

def test_olt_create_rejects_unknown_vendor() -> None:
    with pytest.raises(ValidationError):
        OltCreate(name="X", host="10.0.0.1", vendor="huawei",
                  cli_username="u", cli_password="p", snmp_community="c")


def test_olt_create_rejects_overlong_model() -> None:
    with pytest.raises(ValidationError):
        OltCreate(name="X", host="10.0.0.1", model="C" * 51,
                  cli_username="u", cli_password="p", snmp_community="c")


async def test_create_olt_without_driver_is_501() -> None:
    body = OltCreate(name="X", host="10.0.0.1", vendor="cdata", model="FD1602S",
                     cli_username="u", cli_password="p", snmp_community="c")
    with pytest.raises(NotSupportedError):
        await olt_service.create_olt(MagicMock(), body, _manager())


# --- 6. id filter raksasa -----------------------------------------------------

async def test_search_rejects_huge_filter_id() -> None:
    with pytest.raises(ValidationAppError, match="Invalid"):
        await onu_service.search_onus(
            MagicMock(), _manager(), q=None, sort="serial", page=1, size=10,
            vlan_ids=["9" * 30])


async def test_search_rejects_huge_olt_id() -> None:
    with pytest.raises(ValidationAppError, match="Invalid"):
        await onu_service.search_onus(
            MagicMock(), _manager(), q=None, sort="serial", page=1, size=10,
            olt_ids=[2**63])


# --- 7. token SSE sekali pakai ------------------------------------------------

async def test_consume_sse_token_only_once(monkeypatch) -> None:
    row = Setting(key=auth_service.CONSUMED_SSE_TOKENS_KEY, value={})
    monkeypatch.setattr(auth_service, "_lock_token_row",
                        AsyncMock(return_value=row))
    exp = datetime.now(UTC).timestamp() + 120
    assert await auth_service.consume_sse_token(MagicMock(), "jti-1", exp) is True
    assert await auth_service.consume_sse_token(MagicMock(), "jti-1", exp) is False
    assert await auth_service.consume_sse_token(MagicMock(), "jti-2", exp) is True


# --- 8. job selesai membangunkan klaim ----------------------------------------

async def test_job_done_callback_wakes_claim_loop() -> None:
    tasks: set = set()
    wake = asyncio.Event()

    async def _noop() -> None:
        return None

    task = asyncio.create_task(_noop())
    tasks.add(task)
    task.add_done_callback(_job_done_callback(tasks, wake))
    await task
    await asyncio.sleep(0)  # beri kesempatan callback berjalan
    assert task not in tasks
    assert wake.is_set()
