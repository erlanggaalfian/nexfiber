"""Putaran 167 C/D.

C1: bukti "sesi CLI lain aktif di jendela klaim" dari job yang
selesai (exists_cli_job_finished_since) is not boleh lahir dari
job yang is not pernah membuka sesi CLI: job cancelled yang belum
pernah diklaim (sapuan cancel_pending), job failed pra-device
(validasi/target not found/anggaran habis sapuan klaim),
dan sukses tanpa sesi CLI (test_connection cli_ok=false,
delete_onu tanpa perintah device). Bukti semu itu membuat
penolakan sesi yang sebenarnya kegagalan sungguhan ditunda tanpa
penalti seolah sesi lain aktif, dan OLT yang CLI-nya mati tidak
pernah ditandai dari jalur itu sampai tenggat penundaan habis.

D1: SNMP get() is not me-retry genErr: agen ZTE menjawab genErr
(kode 5) saat gagal memproses permintaan di bawah beban, bukan
penolakan deterministik. Walk sudah me-retry putaran genErr
(putaran 161 D1); get() langsung DriverError sehingga jalur
LIVE membayar walk cadangan penuh for kegagalan sesaat yang
satu GET ulang bisa selesaikan.
"""

import pytest

from app.repositories import job_repo


class _ScalarDb:
    def __init__(self, value=None):
        self.value = value
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self.value


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_sesi_selesai_hanya_dari_job_yang_membuka_sesi():
    from datetime import UTC, datetime

    db = _ScalarDb(value=999)
    assert await job_repo.exists_cli_job_finished_since(
        db, 31, 77, datetime.now(UTC)) is True
    sql = _sql(db.statements[0])
    # Cancelled hanya bukti bila job sempat diklaim/berjalan
    # (started_at terisi): sapuan cancel_pending membatalkan job
    # yang tidak pernah membuka sesi apa pun.
    assert "started_at IS NOT NULL" in sql
    # Failed pra-device dikecualikan lewat daftar kode galat.
    assert "error_code" in sql
    params = db.statements[0].compile().params
    flat = [v for v in params.values() if isinstance(v, (list, tuple))]
    codes = {c for group in flat for c in group}
    assert "ValidationAppError" in codes
    assert "AttemptsExhausted" in codes
    # Sukses tanpa sesi CLI bukan bukti sesi aktif (paritas
    # _last_progress_at putaran 122).
    assert "cli_ok" in sql
    assert "raw_command" in sql


def test_kode_pra_perangkat_selaras_worker():
    """Daftar nama kode pra-device job_repo is not boleh
    menyimpang dari kelas _PRE_DEVICE_ERRORS worker: daftar ini
    yang membedakan kegagalan sebelum perintah device apa pun
    terkirim dari kegagalan di tengah sesi."""
    from app.worker import main as worker

    expected = {cls.__name__ for cls in worker._PRE_DEVICE_ERRORS}
    assert expected <= set(job_repo.PRE_DEVICE_ERROR_CODES)


# --- D1: retry genErr pada SNMP get() ------------------------------------


class _FakeOidSeq:
    def __iter__(self):
        return iter([1, 3, 6, 1, 2, 1, 1, 3, 0])


class _FakeObjectType:
    def __init__(self, oid, value):
        self._pair = (oid, value)

    def __iter__(self):
        return iter(self._pair)

    def __getitem__(self, i):
        return self._pair[i]


@pytest.mark.asyncio
async def test_get_retry_generr_lalu_sukses(monkeypatch):
    from app.drivers.transport.snmp import SnmpTransport

    t = SnmpTransport("10.0.0.1", "public", 161)
    calls = {"n": 0}

    async def fake_get_cmd(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] <= 2:
            return (None, 5, 1, [_FakeObjectType(_FakeOidSeq(), 0)])
        return (None, 0, 0, [_FakeObjectType(_FakeOidSeq(), 4242)])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get_cmd)
    assert await t.get("1.3.6.1.2.1.1.3.0") == 4242
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_get_generr_persisten_gagal_jujur(monkeypatch):
    from app.core.exceptions import DriverError
    from app.drivers.transport.snmp import SnmpTransport

    t = SnmpTransport("10.0.0.1", "public", 161)
    calls = {"n": 0}

    async def fake_get_cmd(*_args, **_kwargs):
        calls["n"] += 1
        return (None, 5, 1, [_FakeObjectType(_FakeOidSeq(), 0)])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get_cmd)
    with pytest.raises(DriverError):
        await t.get("1.3.6.1.2.1.1.3.0")
    # Anggaran retry yang sama dengan putaran walk: 1 + 2.
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_get_galat_deterministik_tidak_retry(monkeypatch):
    from app.core.exceptions import DriverError
    from app.drivers.transport.snmp import SnmpTransport

    t = SnmpTransport("10.0.0.1", "public", 161)
    calls = {"n": 0}

    async def fake_get_cmd(*_args, **_kwargs):
        calls["n"] += 1
        return (None, 3, 1, [_FakeObjectType(_FakeOidSeq(), 0)])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get_cmd)
    with pytest.raises(DriverError):
        await t.get("1.3.6.1.2.1.1.3.0")
    assert calls["n"] == 1
