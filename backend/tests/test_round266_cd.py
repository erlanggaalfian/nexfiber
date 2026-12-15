"""Putaran 266 rotasi C+D.

C266-1: kepala enqueue berkala scheduler tanpa batas waktu.
C266-2: tick SSE job stream tanpa batas waktu.
C266-3: backup harian kehabisan retry dalam hitungan menit.
D266-1..4: keadaan tidak terbaca pada jalur tulis dinilai gagal
permanen padahal layak retry (pola D263-3).
D266-5: push speed profile verified_existing sukses tanpa write.
D266-6: kandidat PPPoE basi diterima jalur tulis/pengikatan.
D266-7: dua kolom WAN adopsi di luar gerbang wan_frozen.
D266-8: sentinel optik tidak mengosongkan Rx status unknown.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.drivers.types import DriverResult
from app.drivers.zte_c320 import ZteC320Driver
from app.services.genieacs_service import AcsError, GenieAcsClient


class _CliCtx:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


def _driver() -> ZteC320Driver:
    return ZteC320Driver("192.0.2.90", "u", "p", "ssh", 22, "c", 161)


def _vlan_iface(vlan):
    return (
        "interface gpon-onu_1/2/3:46\n"
        "  name Pelanggan\n"
        "  tcont 1 profile 50M\n"
        "  gemport 1 tcont 1\n"
        f"  service-port 1 vport 1 user-vlan {vlan} vlan {vlan}\n"
        "!\n"
    )


def _vlan_mng(vlan):
    return (
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        f"  flow 1 pri 0 vlan {vlan}\n"
        f"  vlan-filter iphost 1 pri 0 vlan {vlan}\n"
        "  gemport 1 flow 1\n"
        "!\n"
    )


# ================================================================ D266-1
# Verifikasi VLAN WAN: keadaan akhir tidak terbaca bukan permanen.

async def _verify_vlan(monkeypatch, verify_text):
    drv = _driver()

    async def fake_state(_cli, _iface):
        return verify_text

    monkeypatch.setattr(drv, "_read_onu_state", fake_state)
    sent = DriverResult(success=True, raw_command="cmd", raw_output="")
    return await drv._verify_wan_vlan_installed(
        object(), "gpon-onu_1/2/3:46", (2, 3, 46), 100, None, sent)


@pytest.mark.asyncio
async def test_d266_1_verifikasi_vlan_tidak_terbaca_transient(monkeypatch):
    result = await _verify_vlan(monkeypatch, "")
    assert not result.success
    assert result.transient is True


@pytest.mark.asyncio
async def test_d266_1_verifikasi_vlan_terparse_salah_permanen(monkeypatch):
    result = await _verify_vlan(
        monkeypatch, _vlan_iface(200) + _vlan_mng(200))
    assert not result.success
    assert result.transient is False


@pytest.mark.asyncio
async def test_d266_1_verifikasi_vlan_terpasang_sukses(monkeypatch):
    result = await _verify_vlan(
        monkeypatch, _vlan_iface(100) + _vlan_mng(100))
    assert result.success


# ================================================================ D266-2
# set_pon_admin: stanza tidak terbaca bukan permanen.

async def _pon_admin(monkeypatch, stanza, enabled=True):
    drv = _driver()
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(object()))

    async def fake_send(_cli, commands, **_kw):
        return DriverResult(success=True,
                            raw_command=" ; ".join(commands), raw_output="")

    async def fake_read(_cli, command, **_kw):
        if "running-config" in command:
            return stanza
        return "gpon-olt_1/2/10 line protocol is up\n"

    monkeypatch.setattr(drv, "_send_config", fake_send)
    monkeypatch.setattr(drv, "_read", fake_read)
    return await drv.set_pon_admin(2, 10, enabled)


@pytest.mark.asyncio
async def test_d266_2_pon_admin_stanza_tidak_terbaca_transient(monkeypatch):
    result = await _pon_admin(
        monkeypatch, "interface gpon-olt_1/2/10\n  linktrap disable\n")
    assert not result.success
    assert result.transient is True


@pytest.mark.asyncio
async def test_d266_2_pon_admin_keadaan_berlawanan_permanen(monkeypatch):
    result = await _pon_admin(
        monkeypatch,
        "interface gpon-olt_1/2/10\n  shutdown\n", enabled=True)
    assert not result.success
    assert result.transient is False


@pytest.mark.asyncio
async def test_d266_2_pon_admin_terbukti_sukses(monkeypatch):
    result = await _pon_admin(
        monkeypatch,
        "interface gpon-olt_1/2/10\n  no shutdown\n", enabled=True)
    assert result.success


# ================================================================ D266-3
# set_vlan_ports: mode port tidak terbaca bukan permanen.

@pytest.mark.asyncio
async def test_d266_3_mode_port_tidak_terbaca_transient(monkeypatch):
    drv = _driver()

    class FakeCli:
        async def show(self, _command, read_timeout=60):
            return "interface xgei_1/19/1\n  description uplink\n!\n"

    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(FakeCli()))
    result = await drv.set_vlan_ports(100, {"xgei_1/19/1": "tagged"})
    assert not result.success
    assert result.transient is True
    assert "could not be read" in result.message


@pytest.mark.asyncio
async def test_d266_3_mode_port_terbaca_jalan(monkeypatch):
    drv = _driver()

    class FakeCli:
        async def show(self, _command, read_timeout=60):
            return ("interface xgei_1/19/1\n"
                    "  switchport mode trunk\n!\n")

    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(FakeCli()))

    async def fake_send(_cli, commands, **_kw):
        return DriverResult(success=True,
                            raw_command=" ; ".join(commands), raw_output="")

    async def fake_write(_cli):
        return "[OK]", None

    monkeypatch.setattr(drv, "_send_config", fake_send)
    monkeypatch.setattr(drv, "_run_write", fake_write)
    result = await drv.set_vlan_ports(100, {"xgei_1/19/1": "tagged"})
    assert result.success


# ================================================================ D266-4
# authorize entry-exists: baseinfo gagal dibaca bukan permanen.

def _authorize_req():
    from app.drivers.types import AuthorizeRequest

    return AuthorizeRequest(
        slot=2, port=3, onu_id=46, onu_type="ALL-ONT",
        serial_number="HWTC12345678", auth_type="sn", name="Pelanggan",
        upload_profile="50M", download_profile="50M", vlan_id=100)


@pytest.mark.asyncio
async def test_d266_4_baseinfo_gagal_dibaca_transient(monkeypatch):
    drv = _driver()
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(object()))

    async def fake_send(_cli, commands, **_kw):
        return DriverResult(
            success=False, raw_command=" ; ".join(commands),
            raw_output="%Code 62391-GPONSRV : The entry is existed. "
                       "This is a re-create operation.",
            message="OLT rejected command")

    async def fake_read(_cli, _command, **_kw):
        return "%Error 99999: System busy, try again later"

    monkeypatch.setattr(drv, "_send_config", fake_send)
    monkeypatch.setattr(drv, "_read", fake_read)
    result = await drv.authorize(_authorize_req())
    assert not result.success
    assert result.transient is True
    assert "baseinfo failed" in result.message


@pytest.mark.asyncio
async def test_d266_4_serial_lain_permanen(monkeypatch):
    drv = _driver()
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(object()))

    async def fake_send(_cli, commands, **_kw):
        return DriverResult(
            success=False, raw_command=" ; ".join(commands),
            raw_output="%Code 62391-GPONSRV : The entry is existed. "
                       "This is a re-create operation.",
            message="OLT rejected command")

    async def fake_read(_cli, _command, **_kw):
        # Format baseinfo nyata (SN:): fixture lama tanpa SN:
        # tidak terparse sama sekali, sehingga tes ini lulus
        # lewat cabang serial-tidak-ter-resolve yang saat itu
        # permanen; sesudah 289 D2 cabang itu transient dan
        # konflik permanen hanya dari serial terparse berbeda.
        return (
            "gpon-onu_1/2/3:46   ALL-ONT     sn      "
            "SN:HWTC87654321         ready\n")

    monkeypatch.setattr(drv, "_send_config", fake_send)
    monkeypatch.setattr(drv, "_read", fake_read)
    result = await drv.authorize(_authorize_req())
    assert not result.success
    assert result.transient is False
    assert "already used by another serial" in result.message


# ================================================================ C266-1
# Kepala enqueue berkala ber-batas waktu.

@pytest.mark.asyncio
async def test_c266_1_kepala_enqueue_macet_dilewati(monkeypatch):
    from app.worker import schedules

    async def hanging_targets(_job_type):
        await asyncio.sleep(3600)

    monkeypatch.setattr(schedules, "_enqueue_targets", hanging_targets)
    monkeypatch.setattr(schedules, "ENQUEUE_HEAD_TIMEOUT_S", 0.05)
    # Di kode lama fungsi ini tidak pernah kembali; batas kepala
    # membuatnya kembali melewati tick ini.
    await asyncio.wait_for(
        schedules.enqueue_for_active_olts("sync_onu_status"), 2)


@pytest.mark.asyncio
async def test_c266_1_kepala_enqueue_sehat_mengantre(monkeypatch):
    from app.worker import schedules

    async def targets(_job_type):
        return [11, 12], {12}

    enqueued = []

    async def fake_enqueue_one(job_type, olt_id):
        enqueued.append((job_type, olt_id))
        return True

    monkeypatch.setattr(schedules, "_enqueue_targets", targets)
    monkeypatch.setattr(schedules, "_enqueue_one", fake_enqueue_one)
    await schedules.enqueue_for_active_olts("save_olt_config")
    # OLT 12 tertutup gerbang save: hanya OLT 11 yang diantrekan.
    assert enqueued == [("save_olt_config", 11)]


@pytest.mark.asyncio
async def test_c266_1_kepala_catchup_backup_macet_dilewati(monkeypatch):
    from app.worker import schedules

    async def hanging_targets(_day_start, _now):
        await asyncio.sleep(3600)

    monkeypatch.setattr(
        schedules, "_missed_backup_targets", hanging_targets)
    monkeypatch.setattr(schedules, "ENQUEUE_HEAD_TIMEOUT_S", 0.05)
    now = datetime(2026, 12, 10, 5, 0, tzinfo=UTC)  # 12:00 WIB
    result = await asyncio.wait_for(
        schedules.enqueue_missed_daily_backup(now), 2)
    assert result == []


# ================================================================ C266-3
# Catch-up backup terdaftar juga per jam.

@pytest.mark.asyncio
async def test_c266_3_catchup_backup_terdaftar_per_jam():
    from app.worker import schedules

    scheduler = schedules.start_scheduler({})
    try:
        jobs = [j for j in scheduler.get_jobs()
                if j.func is schedules.enqueue_missed_daily_backup]
        triggers = sorted(type(j.trigger).__name__ for j in jobs)
        assert triggers == ["DateTrigger", "IntervalTrigger"]
        interval = next(j for j in jobs
                        if type(j.trigger).__name__ == "IntervalTrigger")
        assert interval.trigger.interval == timedelta(hours=1)
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_c266_3_backup_gagal_hari_ini_diantre_ulang(monkeypatch):
    from app.worker import schedules

    async def targets(_day_start, _now):
        return [11, 12], {12}  # 12 sudah sukses hari ini

    enqueued = []

    async def fake_enqueue_one(job_type, olt_id):
        enqueued.append(olt_id)
        return True

    monkeypatch.setattr(
        schedules, "_missed_backup_targets", targets)
    monkeypatch.setattr(schedules, "_enqueue_one", fake_enqueue_one)
    now = datetime(2026, 12, 10, 5, 0, tzinfo=UTC)  # 12:00 WIB
    result = await schedules.enqueue_missed_daily_backup(now)
    assert result == [11]
    assert enqueued == [11]


@pytest.mark.asyncio
async def test_c266_3_sebelum_jam_backup_tidak_mengantre(monkeypatch):
    from app.worker import schedules

    async def targets(_day_start, _now):
        raise AssertionError("kepala tidak boleh dibaca sebelum 02:00")

    monkeypatch.setattr(
        schedules, "_missed_backup_targets", targets)
    now = datetime(2026, 12, 9, 18, 0, tzinfo=UTC)  # 01:00 WIB
    assert await schedules.enqueue_missed_daily_backup(now) == []


# ================================================================ C266-2
# Tick SSE ber-batas waktu: tick macet tidak membekukan stream.

@pytest.mark.asyncio
async def test_c266_2_tick_sse_macet_ping_tetap_jalan(monkeypatch):
    from app.services import job_service

    calls = {"keys": 0}
    now = datetime.now(UTC)

    async def fake_keys(_cutoff, _scope):
        calls["keys"] += 1
        if calls["keys"] == 1:
            await asyncio.sleep(3600)
        return [(7, now)]

    async def fake_fetch(ids, _scope):
        job = SimpleNamespace(
            id=7, job_type="sync_onu_status", olt_id=1, onu_id=None,
            status="success", priority=200, attempts=1, max_attempts=3,
            payload={}, result={}, error_message=None, error_code=None,
            created_by=None, created_at=now, updated_at=now,
            started_at=now, finished_at=now, run_after=now,
            duration_ms=1, locked_at=None, locked_by=None)
        return [job]

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "STREAM_TICK_TIMEOUT_S", 0.05)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)

    frames = []
    stream = job_service.stream_job_events(None, viewer=None)
    try:
        for _ in range(3):
            frames.append(await asyncio.wait_for(stream.__anext__(), 3))
    finally:
        await stream.aclose()
    # Tick pertama macet: ping tetap ter-yield (stream hidup),
    # tick berikutnya yang sehat mengirim frame job.
    assert frames[0] == ": ping\n\n"
    assert any(f.startswith("event: job") for f in frames)


@pytest.mark.asyncio
async def test_c266_2_tick_sse_sehat_tanpa_perubahan(monkeypatch):
    from app.services import job_service

    async def fake_keys(_cutoff, _scope):
        return []

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)
    stream = job_service.stream_job_events(None, viewer=None)
    try:
        frame = await asyncio.wait_for(stream.__anext__(), 3)
    finally:
        await stream.aclose()
    assert frame == ": ping\n\n"


# --- D266-5: verified_existing wajib write sebelum mengaku ter-push ----------


class _PushDb266:
    def __init__(self, profile):
        self.profile = profile

    async def get(self, _model, _pk, **_kw):
        return self.profile

    async def execute(self, _stmt):
        # Bacaan kolom profil awal push (putaran 595).
        profile = self.profile
        return SimpleNamespace(first=lambda: profile)

    async def commit(self):
        pass


def _push_profile266():
    return SimpleNamespace(
        id=7, name="10Mbps", direction="download", speed_kbps=10000,
        olt_id=1, is_active=True, device_profile_id=None)


class _ExistingProfileDriver:
    def __init__(self, *, save_ok):
        self.save_ok = save_ok
        self.saved = 0

    async def create_traffic_profile(self, _name, _direction, _kbps):
        return SimpleNamespace(
            success=False, raw_command="traffic-profile add",
            raw_output="%Error: profile already exist")

    async def list_traffic_profiles(self):
        return [SimpleNamespace(
            name="10Mbps_DN", direction="download", kbps=10000)]

    async def save_config(self):
        self.saved += 1
        return SimpleNamespace(
            success=self.save_ok, raw_command="write",
            raw_output="ok" if self.save_ok else "%Error: busy",
            message=None, transient=not self.save_ok)


async def test_d266_5_verified_existing_write_gagal_tidak_mengaku_terpush(
        monkeypatch):
    from app.core.exceptions import CommandRejectedError, DriverError
    from app.services import speed_profile_service

    monkeypatch.setattr(
        "app.services.onu_service.settings.allow_write_commands", True)
    monkeypatch.setattr(
        speed_profile_service, "log_activity",
        lambda *a, **k: asyncio.sleep(0))
    profile = _push_profile266()
    job = SimpleNamespace(id=99, olt_id=1, created_by=1,
                          payload={"speed_profile_id": 7})
    # Kegagalan write transient: DriverError biasa (worker retry),
    # bukan CommandRejectedError permanen.
    with pytest.raises(DriverError) as excinfo:
        await speed_profile_service.push_to_olt(
            _PushDb266(profile), job,
            _ExistingProfileDriver(save_ok=False))
    assert not isinstance(excinfo.value, CommandRejectedError)
    assert profile.device_profile_id is None


async def test_d266_5_verified_existing_write_sukses_menandai_terpush(
        monkeypatch):
    from app.services import speed_profile_service

    monkeypatch.setattr(
        "app.services.onu_service.settings.allow_write_commands", True)
    monkeypatch.setattr(
        speed_profile_service, "log_activity",
        lambda *a, **k: asyncio.sleep(0))
    profile = _push_profile266()
    job = SimpleNamespace(id=99, olt_id=1, created_by=1,
                          payload={"speed_profile_id": 7})
    driver = _ExistingProfileDriver(save_ok=True)
    out = await speed_profile_service.push_to_olt(
        _PushDb266(profile), job, driver)
    assert driver.saved == 1
    assert profile.device_profile_id == "10Mbps_DN"
    assert out["verified_existing"] is True


# --- D266-6: bukti PPPoE segar untuk jalur tulis/pengikatan -------------------


def _pppoe_tree(username):
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "Username": {"_value": username}}}}}}}}}


class _PppoeSearchClient(GenieAcsClient):
    """Klien ACS palsu: hanya kandidat PPPoE yang ditemukan."""

    def __init__(self, *, refresh_mode):
        self.refresh_mode = refresh_mode
        self._raw_memo = {}

    async def _request(self, _method, path, **_kw):
        if "Username" in path:
            return [{"_id": "CPE-LAMA"}]
        return []

    async def refresh(self, _device_id, _object_name="", **_kw):
        if self.refresh_mode == "error":
            raise AcsError("NBI timeout", transient=True)
        return self.refresh_mode == "queued"

    async def get_device(self, _device_id, **_kw):
        return _pppoe_tree("user@isp")


async def test_d266_6_pppoe_refresh_terantre_tidak_diterima_jalur_tulis():
    # Putaran 269 D1: penolakan keadaan tidak diketahui kini
    # AcsError transient (job retry), bukan None bersih yang
    # runtuh menjadi gagal permanen/sukses palsu delete.
    client = _PppoeSearchClient(refresh_mode="queued")
    with pytest.raises(AcsError) as excinfo:
        await client.find_device_id(
            "ZTEGC00000001", None, pppoe_username="user@isp",
            allow_stale_refresh=True)
    assert excinfo.value.transient is True


async def test_d266_6_pppoe_refresh_gagal_tidak_diterima_jalur_tulis():
    client = _PppoeSearchClient(refresh_mode="error")
    with pytest.raises(AcsError) as excinfo:
        await client.find_device_id(
            "ZTEGC00000001", None, pppoe_username="user@isp",
            allow_stale_refresh=True)
    assert excinfo.value.transient is True


async def test_d266_6_pppoe_refresh_tereksekusi_cocok_diterima():
    client = _PppoeSearchClient(refresh_mode="executed")
    found = await client.find_device_id(
        "ZTEGC00000001", None, pppoe_username="user@isp",
        allow_stale_refresh=True)
    assert found == "CPE-LAMA"


async def test_d266_6_pppoe_panel_tanpa_refresh_tetap_menampilkan():
    client = _PppoeSearchClient(refresh_mode="queued")
    found = await client.find_device_id(
        "ZTEGC00000001", None, pppoe_username="user@isp",
        allow_stale_refresh=False)
    assert found == "CPE-LAMA"


async def test_d266_6_verified_device_raw_none_gagal_tertutup():
    from app.services import tr069_service

    class _Client:
        async def find_device_id(self, *_a, **_k):
            return "CPE-LAMA"

        async def get_device(self, _device_id, **_k):
            return None

        def serial_matches(self, *_a):
            return False

        def ip_matches(self, *_a):
            return False

        def pppoe_matches(self, *_a):
            return False

    onu = SimpleNamespace(
        genieacs_device_id=None, serial_number="ZTEGC00000001",
        pppoe_username="user@isp")
    device_id, raw = await tr069_service._verified_device(
        _Client(), onu, None)
    assert device_id is None and raw is None


# --- D266-7: service_port_indices & wan_remote_access ikut gerbang beku -------


async def test_d266_7_onu_beku_tidak_ditimpa_indeks_dan_remote():
    from datetime import UTC, datetime

    from app.drivers.types import OltInventory, OnuSnapshot
    from app.services import sync_service

    existing = SimpleNamespace(
        id=7, serial_number="TEST00000007", pon_port_id=None,
        onu_index=None, status="unknown", last_sync_at=None,
        last_seen_at=None, onu_type=None, admin_state="enabled",
        name=None, description=None, customer_name=None,
        device_name=None, device_description=None,
        service_port_indices=[1, 2], wan_remote_access=False,
        pppoe_username=None, pppoe_password_enc=None, wan_vlan=None,
        mgmt_ip_mode=None, ip_address=None, wan_ip_address=None,
        wan_mode=None, onu_mode=None, config_method="omci",
        config_state="success", splitter_id=None, zone_id=None,
        onu_type_id=None, registered_at=None)

    class _Result:
        rowcount = 1

        def __init__(self, rows=()):
            self._rows = list(rows)

        def scalars(self):
            return iter(self._rows)

        def all(self):
            return list(self._rows)

        def __iter__(self):
            return iter(self._rows)

    class _Db:
        def __init__(self, frozen):
            self.frozen = frozen
            self.added = []

        async def execute(self, stmt):
            text = str(stmt)
            if "pon_ports" in text and text.strip().lower().startswith(
                    "select"):
                return iter([(6, 1, 9)])
            if "jobs" in text:
                return _Result([7] if self.frozen else [])
            if "activity_logs" in text:
                return _Result([])
            return _Result([existing])

        def add(self, obj):
            self.added.append(obj)

        async def scalar(self, _stmt):
            return None

        async def flush(self):
            pass

        def begin_nested(self):
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _savepoint():
                yield

            return _savepoint()

    class _Driver:
        async def fetch_inventory(self):
            return OltInventory(
                onus=[OnuSnapshot(
                    slot=6, port=1, onu_id=1,
                    serial_number="TEST00000007", status="online",
                    service_port_indices=[3], wan_remote_access=True)],
                vlan_ids=[])

    olt = SimpleNamespace(id=31, status=None, last_sync_at=None,
                          last_error=None, settings=None)
    await sync_service._adopt_inventory(
        _Db(frozen=True), olt, _Driver(), datetime.now(UTC))
    # Snapshot tengah aksi tidak menimpa hasil write-back job.
    assert existing.service_port_indices == [1, 2]
    assert existing.wan_remote_access is False

    await sync_service._adopt_inventory(
        _Db(frozen=False), olt, _Driver(), datetime.now(UTC))
    assert existing.service_port_indices == [3]
    assert existing.wan_remote_access is True


# --- D266-8: sentinel optik mengosongkan Rx status unknown --------------------


async def test_d266_8_sentinel_mengosongkan_rx_unknown(monkeypatch):
    from app.drivers.types import OpticalSample
    from app.services import sync_service

    onu = SimpleNamespace(
        id=7, status="unknown", serial_number="TEST00000007",
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-22.0,
        temperature_c=45.0, voltage_v=3.3, bias_current_ma=12.0,
        last_sync_at=None, registered_at=None)

    async def _positions(_db, _olt_id):
        return {(1, 1, 1): onu}

    async def _noop_lock(*_a, **_k):
        return None

    monkeypatch.setattr(sync_service, "_onus_by_position", _positions)
    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", _noop_lock)

    class _Db:
        def __init__(self):
            self.added = []

        async def execute(self, _stmt):
            class _R:
                def scalars(self):
                    return self

                def all(self):
                    return []

                def __iter__(self):
                    # Probe optik gabungan putaran 270 E.
                    return iter(())

            return _R()

        def add(self, obj):
            self.added.append(obj)

    olt = SimpleNamespace(id=31, settings=None)
    samples = [OpticalSample(
        slot=1, port=1, onu_id=1, serial_number="TEST00000007",
        rx_power_dbm=None, olt_rx_power_dbm=None)]
    await sync_service.sync_onu_optical(
        _Db(), olt, None, samples=samples)
    assert onu.rx_power_dbm is None
    assert onu.olt_rx_power_dbm is None
    assert onu.tx_power_dbm is None


async def test_d266_8_unknown_sampel_sah_tetap_ditulis(monkeypatch):
    from app.drivers.types import OpticalSample
    from app.services import sync_service

    onu = SimpleNamespace(
        id=7, status="unknown", serial_number="TEST00000007",
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-22.0,
        temperature_c=45.0, voltage_v=3.3, bias_current_ma=12.0,
        last_sync_at=None, registered_at=None)

    async def _positions(_db, _olt_id):
        return {(1, 1, 1): onu}

    async def _noop_lock(*_a, **_k):
        return None

    monkeypatch.setattr(sync_service, "_onus_by_position", _positions)
    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", _noop_lock)

    class _Db:
        def __init__(self):
            self.added = []

        async def execute(self, _stmt):
            class _R:
                def scalars(self):
                    return self

                def all(self):
                    return []

                def __iter__(self):
                    # Probe optik gabungan putaran 270 E.
                    return iter(())

            return _R()

        def add(self, obj):
            self.added.append(obj)

    olt = SimpleNamespace(id=31, settings=None)
    samples = [OpticalSample(
        slot=1, port=1, onu_id=1, serial_number="TEST00000007",
        rx_power_dbm=-19.5, tx_power_dbm=2.1, olt_rx_power_dbm=-21.5,
        temperature_c=46.0, voltage_v=3.3, bias_current_ma=12.5)]
    await sync_service.sync_onu_optical(
        _Db(), olt, None, samples=samples)
    assert onu.rx_power_dbm == -19.5
