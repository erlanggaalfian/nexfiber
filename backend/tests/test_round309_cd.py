"""Putaran 309 area C (job/worker) dan D (integrasi device).

D309-1: CancelledError (subclass Exception sejak Python 3.8)
tertelan `except Exception` lebar di jalur driver yang
melanjutkan await perangkat: _port_status membuka sesi CLI
baru sesudah pembatalan batas keras/shutdown, test_connection
tetap menjalankan fase SNMP, _run_write mengirim "n" dan
menilai tidak_selesai, _leave_config berhenti lalu pemanggil
lanjut ke write, helper SNMP best-effort dan fallback CLI
list_pon_ports berjalan sesudah job dibatalkan. Cabang
inventaris driver sudah meneruskan CancelledError secara
eksplisit; titik kelanjutan lain belum.

C309-1: delegasi onu_mode TR-069 idempoten (301 C6)
membandingkan anak aktif hanya pada field inti tanpa
pppoe_password dan nat: simpan kedua yang hanya mengubah
password PPPoE/NAT selagi anak pertama aktif mengadopsi anak
lama, perubahan operator hilang diam-diam di balik sukses
delegasi.

C309-2: _listen_job_notifications menelan CancelledError
lalu loop reconnect berjalan lagi selagi proses berhenti,
dan task tunggu stop/dead dibatalkan tanpa di-await;
advance_active_chains menelan pembatalan tick lalu memajukan
rantai berikutnya; loop heartbeat menelan pembatalannya.

C309-3: _run_bounded memakai wait_for: TimeoutError dari
badan job sendiri (timeout perintah DB) disamarkan sebagai
"melewati batas" dan ditelan menjadi None, pola yang sudah
diperbaiki batas keras worker putaran 143 C1 dengan
asyncio.timeout.

D309-2: transport SNMP membuang varbind ekstra di luar
kontrak pysnmp diam-diam: bulkwalk mengambil row[0] saja
dan melewati baris kosong di tengah halaman, get()
mengambil item[0] saja sehingga varbind kedua dalam satu
baris melewati pemeriksaan konflik 197 D3, walk v1
mengabaikan var_binds[1:]. Walk/get mengklaim utuh padahal
sebagian balasan agen tidak dinilai.
"""

import asyncio
from types import SimpleNamespace

import pytest

from app.core.exceptions import ConflictError, DriverError
from app.drivers.transport import snmp as snmp_transport
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import ZteC320Driver
from app.worker import main as worker
from app.worker.schedules import _run_bounded

BASE = "1.3.6.1.2.1.31.1.1.1.1"


class _Cancel(asyncio.CancelledError, Exception):
    """Pembatalan ber-semantik CPython standar (CancelledError
    adalah subclass Exception sejak 3.8, jadi `except Exception`
    lebar menangkapnya). Runtime tes ini menurunkan
    CancelledError langsung dari BaseException sehingga bentuk
    polosnya tidak pernah tertangkap except Exception dan tes
    tidak bisa membedakan kode lama dari kode baru; kelas ganda
    ini meniru semantik produksi."""


def _driver():
    return ZteC320Driver.__new__(ZteC320Driver)


# --- D309-1: pembatalan tidak membuka sesi/perintah baru ---------------------


class _CancelShowCli:
    def __init__(self):
        self.send_calls = 0

    async def show(self, _command):
        raise _Cancel

    async def send_command(self, _command):
        self.send_calls += 1
        return "xgei_1/1/1 up"


@pytest.mark.asyncio
async def test_d309_1_port_status_pembatalan_tidak_buka_sesi_baru():
    driver = _driver()
    opened = []

    def _open_cli():
        opened.append(1)
        raise AssertionError("sesi baru tidak boleh dibuka")

    driver._open_cli = _open_cli
    cli = _CancelShowCli()
    with pytest.raises(asyncio.CancelledError):
        await driver._port_status(cli, "xgei_1/1/1")
    assert cli.send_calls == 0
    assert opened == []


@pytest.mark.asyncio
async def test_d309_1_run_write_pembatalan_tidak_kirim_n():
    driver = _driver()
    sent = []

    class _Cli:
        async def show(self, _command, read_timeout=None,
                       expect_string=None):
            raise _Cancel

        async def send_command(self, command):
            sent.append(command)
            return ""

    with pytest.raises(asyncio.CancelledError):
        await driver._run_write(_Cli())
    assert sent == []


@pytest.mark.asyncio
async def test_d309_1_test_connection_pembatalan_tidak_lanjut_snmp(
        monkeypatch):
    driver = _driver()
    driver._cli_protocol = "ssh"
    snmp_calls = []

    class _BoomCtx:
        async def __aenter__(self):
            raise _Cancel

        async def __aexit__(self, *_exc):
            return False

    driver._open_cli = lambda: _BoomCtx()

    class _Snmp:
        async def bulkwalk(self, _oid):
            snmp_calls.append(1)
            return []

    driver._snmp = _Snmp()
    with pytest.raises(asyncio.CancelledError):
        await driver.test_connection()
    assert snmp_calls == []


@pytest.mark.asyncio
async def test_d309_1_helper_snmp_pembatalan_diteruskan():
    driver = _driver()

    class _Snmp:
        async def bulkwalk(self, _oid):
            raise _Cancel

    driver._snmp = _Snmp()
    with pytest.raises(asyncio.CancelledError):
        await driver._snmp_uptime_seconds()


@pytest.mark.asyncio
async def test_d309_1_list_pon_ports_pembatalan_tidak_fallback_cli():
    driver = _driver()

    class _Snmp:
        async def bulkwalk(self, _oid):
            raise _Cancel

    driver._snmp = _Snmp()
    with pytest.raises(asyncio.CancelledError):
        await driver.list_pon_ports()


# --- C309-1: delegasi anak ber-password/NAT berbeda tetap konflik ------------


async def _run_delegasi(monkeypatch, body, active_fields):
    from app.services import onu_action_service, tr069_service

    onu = SimpleNamespace(id=3, config_method="tr069",
                          wan_remote_access=False)

    async def fake_onu_and_pon(_db, _oid, _user):
        return onu, SimpleNamespace(slot=1, port=1)

    async def fake_enqueue(_db, _onu_id, _kind, _payload, _user, **_kw):
        raise ConflictError(
            "Job tr069_set_params for this target is still "
            "pending/running", extra={"active_job_id": 55})

    class _Db:
        async def get(self, _model, _id):
            return SimpleNamespace(
                id=55, job_type="tr069_set_params",
                payload={"section": "wan_mode",
                         "fields": active_fields})

    monkeypatch.setattr(onu_action_service, "_onu_and_pon",
                        fake_onu_and_pon)
    monkeypatch.setattr(tr069_service, "enqueue_action", fake_enqueue)
    user = SimpleNamespace(id=1, role="admin")
    return await onu_action_service.run_action(
        _Db(), 3, "onu-mode", body, user, via_job=True)


def _pppoe_body(**over):
    body = {"onu_mode": "routing", "wan_mode": "pppoe",
            "wan_vlan": 100, "pppoe_username": "pelanggan1",
            "pppoe_password": "Baru12345",
            "config_method": "tr069", "confirm": True}
    body.update(over)
    return body


def _pppoe_fields(**over):
    fields = {"onu_mode": "routing", "wan_mode": "pppoe",
              "wan_vlan": 100, "pppoe_username": "pelanggan1",
              "pppoe_password": "Lama12345", "wan_ip": None,
              "subnet_mask": None, "gateway": None, "dns": None}
    fields.update(over)
    return fields


@pytest.mark.asyncio
async def test_c309_1_anak_password_berbeda_tetap_konflik(monkeypatch):
    with pytest.raises(ConflictError):
        await _run_delegasi(monkeypatch, _pppoe_body(), _pppoe_fields())


@pytest.mark.asyncio
async def test_c309_1_anak_password_sama_tetap_di_adopsi(monkeypatch):
    out = await _run_delegasi(
        monkeypatch, _pppoe_body(),
        _pppoe_fields(pppoe_password="Baru12345"))
    assert out["ok"] is True and out["job_id"] == 55


@pytest.mark.asyncio
async def test_c309_1_password_kosong_anak_kept_tetap_di_adopsi(
        monkeypatch):
    body = _pppoe_body()
    del body["pppoe_password"]
    fields = _pppoe_fields(pppoe_password="Tersimpan123",
                           _pppoe_password_kept=True)
    out = await _run_delegasi(monkeypatch, body, fields)
    assert out["ok"] is True and out["job_id"] == 55


@pytest.mark.asyncio
async def test_c309_1_anak_nat_berbeda_tetap_konflik(monkeypatch):
    body = _pppoe_body(nat=False)
    fields = _pppoe_fields(pppoe_password="Baru12345", nat=True)
    with pytest.raises(ConflictError):
        await _run_delegasi(monkeypatch, body, fields)


# --- C309-2: pembatalan loop worker diteruskan -------------------------------


@pytest.mark.asyncio
async def test_c309_2_listener_pembatalan_diteruskan(monkeypatch):
    class _BoomConn:
        async def __aenter__(self):
            raise _Cancel

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(
        worker, "engine",
        SimpleNamespace(connect=lambda: _BoomConn()))
    wake = asyncio.Event()
    stop = asyncio.Event()

    async def _stop_later():
        await asyncio.sleep(0.2)
        stop.set()

    asyncio.create_task(_stop_later())
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            worker._listen_job_notifications(wake, stop), 5)


@pytest.mark.asyncio
async def test_c309_2_advance_chains_pembatalan_diteruskan(monkeypatch):
    from app.services import olt_onboarding

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def execute(self, _stmt):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(
                    all=lambda: [f"{olt_onboarding.KEY_PREFIX}7"]))

        async def rollback(self):
            return None

        async def commit(self):
            return None

    async def fake_advance(_db, _olt_id):
        raise _Cancel

    monkeypatch.setattr(olt_onboarding, "SessionLocal", lambda: _Db())
    monkeypatch.setattr(olt_onboarding, "advance_chain", fake_advance)
    with pytest.raises(asyncio.CancelledError):
        await olt_onboarding.advance_active_chains()


@pytest.mark.asyncio
async def test_c309_2_heartbeat_pembatalan_diteruskan(monkeypatch):
    stop = asyncio.Event()
    monkeypatch.setattr(worker, "JOB_HEARTBEAT_INTERVAL_S", 0.01)

    async def fake_refresh(_sdb, _job_id, started_at=None):
        # Pembatalan mendarat di tengah refresh; stop ikut
        # terpicu seperti jalur _stop_heartbeat.
        stop.set()
        raise _Cancel

    class _Ctx:
        async def __aenter__(self):
            return SimpleNamespace(commit=self._commit)

        async def __aexit__(self, *_exc):
            return False

        async def _commit(self):
            return None

    monkeypatch.setattr(worker, "_control_session", lambda: _Ctx())
    monkeypatch.setattr(worker.job_repo, "refresh_lock", fake_refresh)
    with pytest.raises(asyncio.CancelledError):
        await worker._heartbeat_loop(9, stop, None)


# --- C309-3: TimeoutError badan job bukan batas _run_bounded -----------------


@pytest.mark.asyncio
async def test_c309_3_timeout_badan_diteruskan():
    async def _boom():
        raise TimeoutError("timeout perintah DB")

    with pytest.raises(TimeoutError, match="perintah DB"):
        await _run_bounded(_boom(), 60.0, "uji")


@pytest.mark.asyncio
async def test_c309_3_batas_sungguhan_tetap_none():
    async def _hang():
        await asyncio.sleep(60)

    assert await _run_bounded(_hang(), 0.05, "uji") is None


# --- D309-2: varbind ekstra SNMP dinilai, bukan dibuang -----------------------


class _PagedBulkCmd:
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    async def __call__(self, engine, auth, target, ctx, non_repeaters,
                       max_reps, obj, lexicographicMode=False):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return None, None, 0, page


class EndOfMibView:
    pass


@pytest.mark.asyncio
async def test_d309_2_bulkwalk_varbind_kedua_dalam_baris_dinilai(
        monkeypatch):
    fake = _PagedBulkCmd([
        [[(f"{BASE}.1", "a"), (f"{BASE}.2", "b")]],
        [[(f"{BASE}.2", EndOfMibView())]],
    ])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    rows = await SnmpTransport("192.0.2.1", "c").bulkwalk(BASE)
    assert rows == [(f"{BASE}.1", "a"), (f"{BASE}.2", "b")]


@pytest.mark.asyncio
async def test_d309_2_bulkwalk_baris_kosong_di_tengah_gagal(monkeypatch):
    fake = _PagedBulkCmd([
        [[(f"{BASE}.1", "a")], [], [(f"{BASE}.2", EndOfMibView())]],
    ])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    with pytest.raises(DriverError, match="empty"):
        await SnmpTransport("192.0.2.1", "c").bulkwalk(BASE)


class _FakeObjectType:
    def __init__(self, oid, value):
        self._pair = (oid, value)

    def __iter__(self):
        return iter(self._pair)

    def __getitem__(self, i):
        return self._pair[i]


@pytest.mark.asyncio
async def test_d309_2_get_varbind_kedua_dalam_baris_konflik(monkeypatch):
    oid = "1.3.6.1.2.1.2.2.1.10.7"
    var_binds = [[_FakeObjectType(oid, 100), _FakeObjectType(oid, 200)]]

    async def fake_get_cmd(*_args, **_kwargs):
        return (None, 0, 0, var_binds)

    monkeypatch.setattr(snmp_transport, "getCmd", fake_get_cmd)
    with pytest.raises(DriverError):
        await SnmpTransport("192.0.2.1", "c").get(oid)


@pytest.mark.asyncio
async def test_d309_2_walk_v1_varbind_ekstra_gagal(monkeypatch):
    calls = {"n": 0}

    async def fake_next_cmd(engine, auth, target, ctx, obj):
        calls["n"] += 1
        if calls["n"] == 1:
            return None, None, 0, [
                _FakeObjectType(f"{BASE}.1", "a"),
                _FakeObjectType(f"{BASE}.2", "b")]
        return None, 2, 1, []

    monkeypatch.setattr(snmp_transport, "nextCmd", fake_next_cmd)
    with pytest.raises(DriverError):
        await SnmpTransport(
            "192.0.2.1", "c", version="1").bulkwalk(BASE)
