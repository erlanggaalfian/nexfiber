"""Putaran 303 (rotasi C/D).

D303-1: bentuk bersubjek penolakan "already exists" tanpa % lolos
deteksi galat CLI. Perangkat menyatakan penolakan yang sama dalam
bentuk bersubjek untuk ketiadaan ("Flow does not exist.", dinilai
_SUBJECT_ABSENCE_RE sejak 299 D1/301 D5), dan bentuk %Code-nya
terbukti live ("%Code 66661 The service is already existed",
zte_onu_actions). Bentuk polos bersubjeknya ("Vlan 100 already
exists", "The entry is existed.") tidak tertangkap is_error_output:
perintah create yang ditolak perangkat terbaca sukses palsu dan
urutan config lanjut di atas keadaan yang tidak dibuat perintah itu.
Penjaga yang sama dengan bentuk ketiadaan: subjek dibatasi token
berbentuk nama/interface, frasa menutup baris, baris berawalan
description/name adalah echo perintah, bukan pernyataan device.
"""

from datetime import UTC, datetime

import pytest

from app.drivers.errors import (
    ZTE_ERROR_PATTERNS,
    is_absence_output,
    is_error_output,
)
from app.drivers.onu_report import (
    NOT_REPORTED,
    _changes_cell,
    _def_prio_cell,
    _distance_cell,
    _duration_cell,
    _max_frame_cell,
    history_block,
    lan_block,
    wan_block,
)


def test_d303_1_subject_already_exists_is_rejection():
    for out in (
        "Vlan 100 already exists",
        "ONU 1 already exists.",
        "The entry is existed.",
        "service is already existed",
        "gpon-onu_1/2/3:4 already exists",
        "ZXAN# Vlan 100 already exists",
    ):
        assert is_error_output(out, ZTE_ERROR_PATTERNS) is True, out


def test_d303_1_subject_already_exists_echoes_stay_clean():
    for out in (
        "description Vlan 100 already exists cafe",
        "name already exists",
        "description cafe already exists",
        "Vlan 100 already exists in the plan notes for tomorrow",
        "onu 5 type HG8145V5 sn ZTEGC1234567",
        "profile already exist cafe",
    ):
        assert is_error_output(out, ZTE_ERROR_PATTERNS) is False, out


def test_d303_2_prompt_merged_subject_absence_is_absence():
    # D303-2: pernyataan ketiadaan bersubjek yang tergabung prompt
    # pada satu baris ("ZXAN# Flow does not exist.") lolos
    # is_absence_output: _error_line_body hanya mengupas prompt
    # bila sisanya berawalan % atau kata error/code, jadi baris
    # prompt+pernyataan bersubjek tidak pernah dinilai bentuk
    # subjeknya. Akibatnya perintah hapus absent_ok yang targetnya
    # sudah terhapus gagal permanen alih-alih dianggap tujuan
    # tercapai — persis kegagalan yang absent_ok ada untuk mencegah.
    for out in (
        "ZXAN# Flow does not exist.",
        "ZXAN# Vlan 100 not found",
        "OLT(gpon-onu-mng 1/2/3:46)# Flow does not exist.",
    ):
        assert is_absence_output(out) is True, out
    for out in (
        "ZXAN# description Flow does not exist cafe",
        "cafe# operation failed kemarin",
        "ZXAN# show running-config",
    ):
        assert is_absence_output(out) is False, out


def test_d303_3_report_cells_never_explode_on_bad_tokens():
    # D303-3 (audit D putaran 303): _max_frame_cell/_def_prio_cell
    # memakai isdigit()+int() polos — token digit Unicode ('²')
    # dan token 5000 digit meledakkan ValueError dan menjatuhkan
    # seluruh laporan Status ONU; _changes_cell meneruskan token
    # raksasa utuh; jarak/durasi tanpa batas kewajaran tampil
    # sebagai fakta. _small_int memang ada untuk token ini.
    for token in ("²", "9" * 5000, "١٦٣٢", "-99", "1e9"):
        assert _max_frame_cell(token) == "--", token
        assert _def_prio_cell(token) == "--", token
        assert _changes_cell(token) == "--", token
    assert _max_frame_cell("1518") == "1518"
    assert _def_prio_cell("5") == "5"
    assert _changes_cell("12") == "12"
    assert _distance_cell("1832m") == "1832m"
    assert _distance_cell("9999999m") == "--"
    assert _distance_cell("0m") == "--"
    assert _duration_cell("3h 04m 31s") == "3h 04m 31s"
    assert _duration_cell("999999999999999999h") == "--"
    # Jalur laporan utuh tidak meledak pada baris rusak.
    out = lan_block("eth_0/1 auto unlock ² 3")
    assert "²" not in out


def test_d303_4_wan_block_host_out_of_range_shows_device_text():
    # D303-4: blok host ada tetapi Host ID di luar 1..64 membuat
    # claims kosong dan wan_block mengembalikan string kosong —
    # seksi WAN laporan kosong tanpa penjelasan, berbeda dari
    # jalur tanpa blok host yang menampilkan teks device.
    for host_id in ("0", "65"):
        out = wan_block(f"Host ID: {host_id}\nCurrent IP: 10.0.0.5")
        assert out != "", host_id
        assert "10.0.0.5" in out, host_id


def test_d303_5_history_block_rejects_impossible_dates():
    # D303-5: regex histori hanya menuntut bentuk tanggal, jadi
    # tanggal mustahil dan authpass sentinel 0000-00-00 tampil
    # sebagai riwayat perangkat.
    impossible = (
        "1 2026-99-99 99:99:99 2026-13-45 25:61:61 DyingGasp")
    assert history_block(impossible) == NOT_REPORTED
    sentinel_auth = (
        "1 0000-00-00 00:00:00 2026-12-01 10:00:00 DyingGasp")
    assert history_block(sentinel_auth) == NOT_REPORTED
    backwards = (
        "1 2026-12-02 10:00:00 2026-12-01 09:00:00 DyingGasp")
    assert history_block(backwards) == NOT_REPORTED
    valid = "1 2026-12-01 09:00:00 2026-12-02 10:00:00 DyingGasp"
    assert "Power Fail" in history_block(valid)
    online = "1 2026-12-01 09:00:00 0000-00-00 00:00:00"
    assert "ONU is currently online" in history_block(online)


def test_c303_3_session_refusal_touched_only_multi_session_writes():
    # C303-3: penundaan penolakan sesi tidak mencatat bukti
    # sentuh perangkat. Handler multi-sesi tulis (push_speed_
    # profile: sesi create menerapkan profil, sesi save ditolak)
    # bisa sudah menyentuh perangkat; pembatalan retry-nya
    # kehilangan penanda divergensi (kelas 299 C2). Job satu-sesi
    # ditolak di connect = belum menyentuh; job baca multi-sesi
    # tidak mengubah konfigurasi.
    from app.worker import main as worker_main

    touched = worker_main._session_refusal_touched
    assert touched("push_speed_profile") is True
    assert touched("replace_onu") is True
    assert touched("create_vlan") is False
    assert touched("refresh_onu_detail") is False
    assert touched("sync_unconfigured") is False
    assert touched(None) is False


@pytest.mark.asyncio
async def test_c303_3_deferred_fresh_forwards_touched(monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app.repositories import job_repo
    from app.worker import main as worker_main

    token = datetime.now(UTC)
    job = SimpleNamespace(id=9, status="running", started_at=token)
    captured = {}

    class _Db:
        async def get(self, _model, _id, populate_existing=False):
            return job

    @asynccontextmanager
    async def fake_session():
        yield _Db()

    async def fake_requeue(db, _job, delay, reason, **kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(worker_main, "_control_session", fake_session)
    monkeypatch.setattr(job_repo, "requeue_unpenalized", fake_requeue)
    ok = await worker_main._requeue_deferred_fresh(
        9, token, "sesi ditolak", device_may_be_touched=True)
    assert ok is True
    assert captured["device_may_be_touched"] is True


@pytest.mark.asyncio
async def test_c303_4_listener_half_open_reconnects(monkeypatch):
    # C303-4: listener LISTEN/NOTIFY menunggu hanya stop atau
    # event terminasi asyncpg. Koneksi half-open (NAT timeout,
    # jaringan DB putus tanpa RST) tidak pernah memicu terminasi,
    # jadi notify mati diam-diam sampai worker restart. Probe
    # berkala SELECT 1 pada koneksi yang sama harus memicu
    # reconnect jalur yang sudah ada.
    import asyncio
    from types import SimpleNamespace

    from app.worker import main as worker_main

    monkeypatch.setattr(worker_main, "LISTEN_PROBE_INTERVAL_S", 0.05)
    monkeypatch.setattr(worker_main, "LISTEN_PROBE_TIMEOUT_S", 0.05)

    class _DriverConn:
        def __init__(self, dead):
            self.dead = dead
            self.callback = None

        async def add_listener(self, _channel, cb):
            self.callback = cb

        def add_termination_listener(self, _cb):
            pass

        async def remove_listener(self, _channel, _cb):
            pass

        def remove_termination_listener(self, _cb):
            pass

        async def fetchval(self, _sql):
            if self.dead:
                await asyncio.sleep(10)
            return 1

    conns = [_DriverConn(dead=True), _DriverConn(dead=False)]

    class _Engine:
        def __init__(self):
            self.connects = 0

        def connect(self):
            idx = min(self.connects, len(conns) - 1)
            self.connects += 1
            driver_conn = conns[idx]

            class _CM:
                async def __aenter__(self):
                    return SimpleNamespace(
                        get_raw_connection=lambda: _raw(driver_conn))

                async def __aexit__(self, *_exc):
                    return False

            async def _raw(dc):
                return SimpleNamespace(driver_connection=dc)

            return _CM()

    engine = _Engine()
    monkeypatch.setattr(worker_main, "engine", engine)
    wake, stop = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(
        worker_main._listen_job_notifications(wake, stop))
    try:
        # Jeda reconnect listener 5 detik sesudah probe gagal:
        # tunggu melewati jeda itu, bukan tepat di batasnya.
        for _ in range(240):
            if engine.connects >= 2:
                break
            await asyncio.sleep(0.05)
        assert engine.connects >= 2, "listener tidak reconnect"
        conns[1].callback()
        await asyncio.wait_for(wake.wait(), timeout=2)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)


def test_d303_6_pon_state_unreadable_marked_none():
    # D303-6: agen menjawab ifOperStatus 6 (notPresent, kartu
    # dicabut) atau enum rusak untuk PON yang ada di peta nama:
    # parser melewatinya diam-diam dan refresh tidak menulis
    # apa pun, jadi oper_state "up" lama bertahan selamanya.
    # PON berbaris status tetapi nilainya di luar peta wajib
    # ditandai tidak terbaca (None) supaya refresh menulis
    # NULL; PON tanpa baris status tetap absen (nilai lama
    # dipertahankan), dan walk kosong tetap {}.
    from app.drivers.zte_c320 import (
        _parse_pon_admin_states,
        _parse_pon_oper_states,
    )

    names = [
        ("1.3.6.1.2.1.31.1.1.1.1.285278721", "gpon_1/2/1"),
        ("1.3.6.1.2.1.31.1.1.1.1.285278722", "gpon_1/2/2"),
        ("1.3.6.1.2.1.31.1.1.1.1.285278723", "gpon_1/2/3"),
    ]
    oper = [
        ("1.3.6.1.2.1.2.2.1.8.285278721", "6"),
        ("1.3.6.1.2.1.2.2.1.8.285278722", "99"),
    ]
    assert _parse_pon_oper_states(names, oper) == {
        (2, 1): None, (2, 2): None}
    assert _parse_pon_oper_states(names, []) == {}
    admin = [("1.3.6.1.2.1.2.2.1.7.285278721", "3")]
    assert _parse_pon_admin_states(names, admin) == {(2, 1): None}


@pytest.mark.asyncio
async def test_d303_6_refresh_clears_unreadable_pon_state(monkeypatch):
    # Refresh menulis NULL untuk PON tidak terbaca, dan tidak
    # menyentuh PON yang absen dari hasil parse.
    from types import SimpleNamespace

    from app.services import sync_service

    captured = []

    class _Db:
        async def execute(self, stmt):
            captured.append(str(stmt.compile(
                compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(rowcount=1)

    async def _noop_lock(db, olt_id):
        return None

    async def _no_busy(db, olt_id):
        return set()

    monkeypatch.setattr(
        sync_service, "_lock_olt_row_before_pon_writes", _noop_lock)
    monkeypatch.setattr(
        sync_service, "_pon_admin_busy_pairs", _no_busy)
    olt = SimpleNamespace(id=7)
    written = await sync_service._refresh_pon_oper_states(
        _Db(), olt, driver=None,
        prefetched=({(2, 1): None, (2, 2): "up"}, None))
    assert written == 2
    joined = "\n".join(captured)
    assert "oper_state=NULL" in joined.replace(" ", "")
    assert "'up'" in joined


@pytest.mark.asyncio
async def test_d303_7_cleanup_lock_conflict_retried(monkeypatch):
    # D303-7: enqueue_device_cleanup menelan semua ConflictError
    # sebagai warning. Konflik batas kunci advisory per device
    # (5 detik) bukan dedup: record terdisplace/replace tidak
    # dirujuk baris DB mana pun sesudah binding berpindah, jadi
    # sapuan pemulihan tidak pernah menemukannya dan record
    # yatim bertahan permanen. Konflik tanpa active_job_id
    # wajib di-retry sekali; konflik dedup (active_job_id ada)
    # berarti job yang sama sudah aktif dan tidak di-retry.
    from app.core.exceptions import ConflictError
    from app.services import job_service, tr069_service

    monkeypatch.setattr(tr069_service, "_CLEANUP_RETRY_DELAY_S", 0.0)
    calls = []

    async def flaky_enqueue(_db, job_type, *, olt_id, onu_id, payload,
                            created_by):
        calls.append(payload["cleanup_device_id"])
        if len(calls) == 1:
            raise ConflictError(
                "Another request for the same target is still "
                "being processed; try again shortly")

    monkeypatch.setattr(job_service, "enqueue", flaky_enqueue)
    await tr069_service.enqueue_device_cleanup(
        object(), olt_id=9, onu_id=42, device_id="dev-A",
        created_by=1)
    assert calls == ["dev-A", "dev-A"]

    calls.clear()

    async def dedup_enqueue(_db, job_type, *, olt_id, onu_id, payload,
                            created_by):
        calls.append(payload["cleanup_device_id"])
        raise ConflictError(
            "Job tr069_delete_device for this target is still "
            "pending/running", extra={"active_job_id": 123})

    monkeypatch.setattr(job_service, "enqueue", dedup_enqueue)
    await tr069_service.enqueue_device_cleanup(
        object(), olt_id=9, onu_id=42, device_id="dev-B",
        created_by=1)
    assert calls == ["dev-B"]
