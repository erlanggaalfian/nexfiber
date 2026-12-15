"""Putaran 128 C/D: save_olt_config is not boleh berulang dalam
jendela intervalnya, batas baca write mengikuti durasi write TGR
terukur, move ke PON down digerbangi di enqueue + worker, dan satu
putaran walk SNMP yang timeout is not membuang seluruh walk optik.

Bukti produksi 2026-12-07: save sukses 12:11:24 for semua OLT,
worker restart deploy 12:16:18, lalu save lagi 12:18:21 (7-minute time limit
sesudahnya) karena jalan pertama scheduler selalu boot+120 seconds
tanpa memeriksa sukses terakhir. History 2026-12-05 lebih parah:
save tiap 6-15-minute time limit selama sore deploy beruntun. Anti-tumpuk lama
(partial unique + OLT_LEVEL_SINGLE_ACTIVE) only mencegah job aktif
bersamaan, not enqueue ulang after sukses cepat.

Durasi write TGR 7 hari: sukses percobaan pertama p95 total job
145,8 seconds, maksimum 214,1 seconds; write device terukur
117-140 seconds (putaran 125). Batas baca 150 seconds only menyisakan
margin sekitar 10 seconds di atas write terlama teramati.

Optik TGR 7 hari: 183 dari 582 job sync_onu_optical gagal (31%),
semuanya timeout walk tabel Rx ONU; walk sukses rata-rata 90,8
detik (sekitar 83 putaran GETBULK). Satu putaran yang diam lebih
dari 12 seconds (timeout 3 seconds x 4 percobaan transport) membuang
seluruh walk dan siklus berikutnya mengulang dari nol.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    CommandRejectedError,
    DriverError,
    ValidationAppError,
)
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import ZteC320Driver
from app.services import onu_service
from app.worker import schedules

NOW = datetime(2026, 12, 7, 12, 18, 21, tzinfo=UTC)


# --- C128-1: gerbang save per interval -------------------------------------


def test_save_due_tanpa_sukses_sebelumnya():
    assert schedules.save_config_due(None, NOW, 60) is True


def test_save_due_sukses_tujuh_menit_lalu_ditahan():
    # Kasus nyata 12:11:24 -> tick restart 12:18:21.
    last = NOW - timedelta(minutes=7)
    assert schedules.save_config_due(last, NOW, 60) is False


def test_save_due_batas_interval_tepat_dilepas():
    # Jangkar created_at tick: tick tepat satu interval sesudah
    # sukses sebelumnya harus jalan, bukan tertunda satu interval
    # lagi (jangkar finished_at akan melewatkan tick bergantian).
    assert schedules.save_config_due(NOW - timedelta(minutes=59), NOW, 60) is False
    assert schedules.save_config_due(NOW - timedelta(minutes=60), NOW, 60) is True
    assert schedules.save_config_due(NOW - timedelta(minutes=61), NOW, 60) is True


def test_save_due_interval_kecil_dihormati():
    assert schedules.save_config_due(NOW - timedelta(minutes=4), NOW, 5) is False
    assert schedules.save_config_due(NOW - timedelta(minutes=6), NOW, 5) is True


class _GateSession:
    """SessionLocal palsu for enqueue_for_active_olts: query OLT
    aktif dan query sukses save terakhir dibedakan dari teks stmt."""

    def __init__(self, state):
        self.state = state

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute(self, stmt, *_a, **_kw):
        text = str(stmt)
        if "jobs" in text:
            rows = [(olt_id, last) for olt_id, last
                    in self.state["last_success"].items()]
            return SimpleNamespace(all=lambda: rows)
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(
                all=lambda: list(self.state["olt_ids"])))

    async def commit(self):
        return None

    async def rollback(self):
        return None


async def test_enqueue_save_melewati_olt_yang_baru_sukses(monkeypatch):
    state = {
        "olt_ids": [158, 1159],
        "last_success": {
            158: datetime.now(UTC) - timedelta(minutes=7),
            1159: datetime.now(UTC) - timedelta(minutes=61),
        },
    }
    enqueued: list[int] = []

    async def _settings(_db):
        return {"auto_save_config_enabled": True,
                "auto_save_config_minutes": 60}

    async def _enqueue(_db, _job_type, *, olt_id, priority):
        enqueued.append(olt_id)
        return SimpleNamespace(id=1)

    from app.core import config as app_config
    from app.services import job_service

    monkeypatch.setattr(app_config.settings, "allow_write_commands", True)
    monkeypatch.setattr(
        "app.services.olt_service.get_advanced_settings", _settings)
    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _GateSession(state))
    monkeypatch.setattr(job_service, "enqueue", _enqueue)
    await schedules.enqueue_for_active_olts("save_olt_config")
    # 158 baru save 7 menit lalu: tick restart tidak mengulanginya.
    # 1159 sudah lewat interval: tetap diantre.
    assert enqueued == [1159]


async def test_enqueue_job_lain_tidak_ikut_tergerbang(monkeypatch):
    state = {"olt_ids": [158, 1159], "last_success": {}}
    enqueued: list[int] = []

    async def _enqueue(_db, _job_type, *, olt_id, priority):
        enqueued.append(olt_id)
        return SimpleNamespace(id=1)

    from app.services import job_service

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _GateSession(state))
    monkeypatch.setattr(job_service, "enqueue", _enqueue)
    await schedules.enqueue_for_active_olts("sync_onu_status")
    assert enqueued == [158, 1159]


# --- C128-2: batas baca write 240 detik ------------------------------------


class _WriteCli:
    def __init__(self):
        self.show_kwargs: list[dict] = []

    async def show(self, command: str, read_timeout: float = 60,
                   expect_string=None) -> str:
        self.show_kwargs.append({"read_timeout": read_timeout})
        return "Writing configuration into flash........[OK]\nGPON#"

    async def send_command(self, command: str) -> str:
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None


async def test_batas_baca_write_240_detik(monkeypatch):
    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="<redacted>",
        cli_protocol="ssh", cli_port=22,
        snmp_community="public", snmp_port=161)
    cli = _WriteCli()
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is True
    assert cli.show_kwargs[0]["read_timeout"] == 240
    # Rantai retry terburuk tetap jauh di bawah batas keras job
    # 1800 detik: 3 percobaan x 240 + backoff 90.
    assert 3 * 240 + 90 < 1800


# --- C128-3: move ke PON down digerbangi -----------------------------------


def _pon(oper_state, pon_id=77):
    return SimpleNamespace(id=pon_id, olt_id=9, slot=1, port=4,
                           oper_state=oper_state, max_onus=128)


def test_pon_down_message_hanya_untuk_down_eksplisit():
    assert onu_service.pon_move_down_error(_pon("down")) is not None
    assert "1/4" in onu_service.pon_move_down_error(_pon("down"))
    assert onu_service.pon_move_down_error(_pon("up")) is None
    assert onu_service.pon_move_down_error(_pon(None)) is None
    assert onu_service.pon_move_down_error(_pon("")) is None


class _MoveDb:
    def __init__(self, target):
        self.target = target

    async def get(self, _model, _id):
        return self.target

    async def scalar(self, stmt):
        # Gerbang PON-penuh move (putaran 181): kunci PON menjawab
        # target yang sama, hitungan indeks 0 (tidak penuh).
        text = str(stmt).lower()
        if "count(" in text:
            return 0
        if "from pon_ports" in text:
            return self.target
        if "from olts" in text:
            return SimpleNamespace(max_onu_per_port=128)
        return None

    async def execute(self, stmt, *_a, **_kw):
        # Target PON kolom (595) atau kapasitas default OLT (587).
        if "pon_ports" in str(stmt):
            target = self.target
            return SimpleNamespace(first=lambda: target)
        return SimpleNamespace(first=lambda: (128,))


def _onu(pon_port_id=55):
    return SimpleNamespace(id=5, olt_id=9, pon_port_id=pon_port_id,
                           splitter_id=None, vlan_id=None,
                           serial_number="ZTEGC0000001")


async def test_enqueue_move_ke_pon_down_ditolak_422():
    with pytest.raises(ValidationAppError) as exc:
        await onu_service._validate_job_payload(
            _MoveDb(_pon("down")), _onu(), "move_onu",
            {"pon_port_id": 77})
    assert "not active" in str(exc.value)


async def test_enqueue_move_ke_pon_up_lolos():
    await onu_service._validate_job_payload(
        _MoveDb(_pon("up")), _onu(), "move_onu", {"pon_port_id": 77})


async def test_enqueue_move_ke_pon_tanpa_oper_state_lolos():
    # oper_state belum tersinkron (None) bukan bukti PON mati.
    await onu_service._validate_job_payload(
        _MoveDb(_pon(None)), _onu(), "move_onu", {"pon_port_id": 77})


class _MoveDriver:
    def __init__(self):
        self.deleted = False

    async def delete_onu(self, *_a, **_kw):
        self.deleted = True
        raise AssertionError("delete is not boleh terpanggil")


async def test_worker_move_pon_down_gagal_sebelum_delete(monkeypatch):
    onu = _onu()
    old_pon = _pon("up", pon_id=55)
    target = _pon("down")

    async def _load(_db, _job):
        return onu, old_pon

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service, "_load", _load)
    driver = _MoveDriver()
    job = SimpleNamespace(payload={"pon_port_id": 77})
    with pytest.raises(CommandRejectedError) as exc:
        await onu_service.move_onu(_MoveDb(target), job, driver)
    assert "not active" in str(exc.value)
    assert driver.deleted is False


async def test_worker_move_resumed_tidak_diblokir_pon_down(monkeypatch):
    # Baris sudah di PON tujuan (percobaan sebelumnya): gerbang
    # down tidak boleh mengunci kelanjutan authorize idempoten.
    onu = _onu(pon_port_id=77)
    target = _pon("down")

    async def _load(_db, _job):
        return onu, target

    async def _prereqs(*_a, **_kw):
        raise RuntimeError("prereqs-reached")

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service, "_load", _load)
    monkeypatch.setattr(onu_service, "_validate_reauthorize_prereqs",
                        _prereqs)
    job = SimpleNamespace(payload={"pon_port_id": 77})
    with pytest.raises(RuntimeError, match="prereqs-reached"):
        await onu_service.move_onu(_MoveDb(target), job, _MoveDriver())


# --- D128-1: retry putaran walk SNMP yang timeout ---------------------------


class _FakeOid:
    def __init__(self, s):
        self._s = s

    def __str__(self):
        return self._s


def _row(oid, value):
    return [[(_FakeOid(oid), value)]]


async def test_walk_putaran_timeout_di_coba_lagi_dengan_repetisi_kecil(
        monkeypatch):
    t = SnmpTransport("10.0.0.1", "public", 161)
    reps: list[int] = []
    calls = {"n": 0}

    async def fake_bulk_cmd(*args, **_kwargs):
        reps.append(args[5])
        calls["n"] += 1
        if calls["n"] == 1:
            return (None, 0, 0, _row("1.3.6.1.2.1.1.1.0", "a"))
        if calls["n"] == 2:
            return ("No SNMP response received before timeout", 0, 0, None)
        if calls["n"] == 3:
            return (None, 0, 0, _row("1.3.6.1.2.1.1.2.0", "b"))
        # Akhir walk agen nyata: varbind exception EndOfMibView
        # (putaran 140 D3), bukan halaman kosong.
        from pysnmp.hlapi.asyncio import EndOfMibView

        return (None, 0, 0, _row("1.3.6.1.2.1.1.2.0", EndOfMibView()))

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk_cmd)
    rows = await t.bulkwalk("1.3.6.1.2.1.1")
    assert rows == [("1.3.6.1.2.1.1.1.0", "a"), ("1.3.6.1.2.1.1.2.0", "b")]
    # Putaran timeout diulang dengan maxRepetitions lebih kecil
    # (permintaan lebih ringan untuk agen yang sedang lambat).
    assert reps == [25, 25, 10, 10]


async def test_walk_timeout_terus_gagal_jujur_sesudah_retry_terbatas(
        monkeypatch):
    t = SnmpTransport("10.0.0.1", "public", 161)
    reps: list[int] = []

    async def fake_bulk_cmd(*args, **_kwargs):
        reps.append(args[5])
        return ("No SNMP response received before timeout", 0, 0, None)

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk_cmd)
    with pytest.raises(DriverError) as exc:
        await t.bulkwalk("1.3.6.1.2.1.1")
    assert "failed" in str(exc.value)
    # 1 percobaan awal + 2 retry putaran, lalu menyerah jujur.
    assert reps == [25, 10, 5]


async def test_walk_error_status_tidak_di_retry(monkeypatch):
    # Agen MENJAWAB dengan error-status deterministik: bukan
    # timeout; mengulang putaran yang sama hanya membebani agen.
    # Status 2 (noSuchName) mewakili kelas deterministik itu;
    # genErr (5) dikecualikan sejak putaran 161 (agen gagal
    # memproses di bawah beban, di-retry seperti timeout).
    t = SnmpTransport("10.0.0.1", "public", 161)
    calls = {"n": 0}

    async def fake_bulk_cmd(*_args, **_kwargs):
        calls["n"] += 1
        return (None, 2, 0, None)

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk_cmd)
    with pytest.raises(DriverError):
        await t.bulkwalk("1.3.6.1.2.1.1")
    assert calls["n"] == 1


async def test_walk_v1_timeout_di_coba_lagi(monkeypatch):
    t = SnmpTransport("10.0.0.1", "public", 161, version="1")
    calls = {"n": 0}

    class EndOfMibView:
        pass

    async def fake_next_cmd(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return ("No SNMP response received before timeout", 0, 0, None)
        if calls["n"] == 2:
            return (None, 0, 0, [(_FakeOid("1.3.6.1.2.1.1.1.0"), "a")])
        return (None, 0, 0, [(_FakeOid("1.3.6.1.2.1.1.1.0"), EndOfMibView())])

    monkeypatch.setattr("app.drivers.transport.snmp.nextCmd", fake_next_cmd)
    rows = await t.bulkwalk("1.3.6.1.2.1.1")
    assert rows == [("1.3.6.1.2.1.1.1.0", "a")]
    assert calls["n"] == 3
