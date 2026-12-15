"""Putaran 233 backend (rotasi C job/worker + D integrasi device).

C233-1: daftar tipe job multi-sesi (MULTI_SESSION_JOB_TYPES,
        putaran 179 C6) is not lengkap. Handler tulis ONU membuka
        sesi verifikasi serial posisi lalu sesi tulis drivernya,
        authorize/resync membuka sesi list_onu_ids lalu sesi
        authorize, tr069_push dan aksi mgmt-ip/mode pola yang
        sama, dan laporan detail/status membuka sesi segar
        after sesi blok sebelumnya teracuni. Job-job itu yang
        gagal SessionRefusedError on sesi keduanya memang
        memegang sesi CLI selama jendela penilaian penolakan
        sesi job berikutnya, tetapi exists_cli_job_finished_since
        is not menghitungnya sebagai bukti sesi aktif, sehingga
        penolakan sesi yang disebabkan sesi job itu dinilai
        kegagalan sungguhan: attempts terhitung dan OLT bisa
        ditandai unreachable padahal device sehat dan sesi
        only sedang terpakai. Daftar dilengkapi tipe yang
        handlernya terbukti membuka dua sesi; restore_factory
        sengaja is not masuk karena driver menjawab 501 sebelum
        membuka sesi tulis, jadi SessionRefusedError-nya hanya
        bisa lahir dari sesi verifikasi pertama.

C233-2: cabang OltDeletedDuringJob di worker only mencatat
        log dan return dengan asumsi job sudah dibatalkan
        snapshot cancel_running_for_olt. Job baca yang diklaim
        after snapshot diambil (klaim is not mengambil kunci
        baris OLT; recheck membaca OLT yang masih tampak aktif
        sebelum commit hapus) is not ada di daftar batal, jadi
        tertinggal running sampai stale-release dan bisa
        ditutup failed/WorkerDied padahal sebabnya pembatalan
        hapus/nonaktifkan OLT. Cabang itu kini membatalkan
        klaim ini secara ter-fencing token bila job masih
        running on klaimnya.

C233-3: tiga job catch-up bertipe date (partisi activity log,
        backup harian terlewat, purge) is not membawa
        misfire_grace_time; bawaan APScheduler 1 seconds membuat
        blokir loop sesaat tepat on run_date membuangnya
        permanen (trigger date is not punya jalan berikutnya),
        persis kegagalan yang catch-up ini ada for mencegah.
        Tenggang 3600 sejalan cron.

C233-4: anti-tumpuk per-OLT terlalu lebar untuk
        set_vlan_ports, set_port_config, push_speed_profile
        yang targetnya satu baris payload (vlan_db_id, port,
        speed_profile_id): pekerjaan sah on target lain
        is rejected 409 palsu. Ketiganya pindah ke
        PAYLOAD_SINGLE_ACTIVE per target; diskriminator absen
        jatuh ke anti-tumpuk per-OLT is full (gagal-tertutup).

C233-5: jangkar batas absolut penundaan (first_claimed_at)
        is not pernah di-reset kegagalan sungguhan, sehingga
        waktu handler dan backoff percobaan sebelumnya ikut
        menghabiskan anggaran penundaan percobaan berikutnya
        dan job bisa ditutup DeferExpiredError walau queue
        bergerak sehat. Percobaan yang berakhir (mark_failed
        cabang pending, stale-release requeue/orphan)
        mengosongkan jangkar; penundaan di dalam satu percobaan
        (requeue_unpenalized) is not menyentuhnya.

D233-1: akuntansi baris berbentuk (shaped) entri flow di
        onu_report menangkap baris `flow 1 switch switch_0/1`
        yang ada di setiap stanza sehat sebagai entri pri rusak,
        sehingga flow 1 selalu berkonflik: flow1_unreadable
        selalu True (sinkron is not pernah mengosongkan wan_vlan
        yang flow 1-nya benar-benar dicabut device) dan
        pasangan fallback gemport->flow is not pernah ter-resolve.
        Bentuk shaped kini only entri pri/vlan dan baris flow
        telanjang; baris switch adalah subperintah sah lain.

D233-2: peta keadaan mng parse_onu_running_state dibangun
        findall pola persis, jadi baris subperintah terpotong
        (flow pri/vlan, vlan-filter, gemport flow, ip-host,
        security-mgmt, dll.) dilewati diam-diam dan terbaca
        sebagai ketiadaan entri. Builder upsert menghitung
        pencabutan dari entri terbaca, sehingga pencabutan
        entri lama is not terkirim dan device mempertahankan
        konfigurasi lama selagi DB mengaku sudah diganti/dicabut.
        Baris berbentuk subperintah yang gagal pola persisnya
        kini membuat keadaan mng unreadable (None), jatuh ke
        urutan penuh lama.

D233-3: parse_detail_serial menuntut ejaan label persis
        "Serial number"; varian label firmware ("Serial
        Number:", "ONU Serial number:") menjawab None (jalur
        legacy berbasis posisi) padahal labelnya ada, membuka
        gerbang identitas posisi (fail-open). Label kini
        dinormalisasi seperti _kv_map; label ada tetapi nilai
        kosong/rusak/berkonflik menjawab "" (tidak
        terverifikasi), not None.

D233-4: tegangan suplai 0.00 V diterima sebagai pengukuran
        sah padahal sentinel belum terukur (pola Rx 0.00 dan
        jarak 0): refresh detail menimpa bacaan sah tersimpan
        dengan 0.0 karangan. Kini is not diketahui (None).

D233-5: pengecualian redaksi Value persis "default" berlaku
        for semua kata kunci rahasia, sehingga password
        PPPoE pelanggan yang persis "default" masuk log/job
        result dalam teks polos. Pengecualian kini only kata
        kunci `key` (bentuk kata kunci device "key default");
        kata kunci lain gagal-tertutup.

D233-6: wifi-clear melaporkan sukses polos ("OK") padahal
        firmware cannot be menghapus old WPA auth/key (bukti
        docstring build_wifi_clear), sehingga operator mengira
        WiFi bersih sementara SSID hasil restore tetap terkunci
        kunci lama. Katalog aksi dan detail hasil sukses kini
        mengaku reset parsial.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _CaptureDb:
    def __init__(self):
        self.statements = []

    async def scalar(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return None


# ------------------------------------------------------------------- C233-1

_MULTI_SESSION_BARU = (
    "authorize_onu", "resync_onu", "delete_onu", "reboot_onu",
    "set_state", "apply_speed_profile", "set_onu_vlan",
    "tr069_push", "onu_mgmt_ip", "onu_mode",
    "refresh_onu_detail", "read_onu_status",
    # Putaran 287 C2: push membuka sesi create + verifikasi
    # daftar (269 D5) + save_config (266 D5).
    "push_speed_profile",
    # Putaran 289 C4: sync_unconfigured membuka sesi
    # list_unconfigured lalu sesi fallback CLI list_pon_ports
    # bila walk SNMP kosong (C300 SBI).
    "sync_unconfigured",
)

_SATU_SESI = (
    "save_olt_config", "create_vlan", "delete_vlan",
    "set_vlan_ports", "set_port_config",
    "pon_port_admin", "test_connection",
    "backup_olt_config", "sync_speed_profiles",
    "read_onu_running_config", "read_onu_software",
    "restore_factory",
)


def test_daftar_multi_sesi_memuat_handler_dua_sesi():
    for job_type in _MULTI_SESSION_BARU:
        assert job_type in job_repo.MULTI_SESSION_JOB_TYPES
    # Anggota lama tetap.
    for job_type in ("replace_onu", "move_onu", "sync_olt_metrics"):
        assert job_type in job_repo.MULTI_SESSION_JOB_TYPES


def test_daftar_multi_sesi_tidak_memuat_satu_sesi():
    # restore_factory termasuk: driver 501 sebelum sesi tulis
    # dibuka, SessionRefusedError-nya hanya dari sesi pertama.
    for job_type in _SATU_SESI:
        assert job_type not in job_repo.MULTI_SESSION_JOB_TYPES


async def test_bukti_sesi_sql_memuat_tipe_multi_sesi_baru():
    db = _CaptureDb()
    since = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    await job_repo.exists_cli_job_finished_since(db, 31, 999, since)
    sql = _compiled(db.statements[-1])
    assert "SessionRefusedError" in sql
    for job_type in _MULTI_SESSION_BARU:
        assert f"'{job_type}'" in sql
    # Tipe satu sesi tidak ikut cabang pengecualian SessionRefused.
    assert "'save_olt_config'" not in sql
    assert "'restore_factory'" not in sql


async def test_bukti_sesi_dari_job_dua_sesi_yang_ditolak():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r233_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r233_{tag}", host="192.0.2.233", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=user.id,
                      pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            # Job dua sesi yang gagal pada sesi keduanya: handler
            # mulai, sesi verifikasi terbuka, sesi tulis ditolak.
            dua_sesi = Job(
                job_type="authorize_onu", olt_id=olt.id, status="failed",
                run_after=now - timedelta(seconds=60),
                attempts=1, max_attempts=3,
                error_code="SessionRefusedError",
                error_message="Failed to open a CLI session to the OLT",
                handler_started_at=now - timedelta(seconds=30),
                finished_at=now - timedelta(seconds=5),
                created_by=user.id)
            # Job satu sesi dengan bentuk kegagalan yang sama:
            # sesi tidak pernah terbuka, bukan bukti sesi aktif.
            satu_sesi = Job(
                job_type="save_olt_config", olt_id=olt.id, status="failed",
                run_after=now - timedelta(seconds=60),
                attempts=1, max_attempts=3,
                error_code="SessionRefusedError",
                error_message="Failed to open a CLI session to the OLT",
                handler_started_at=now - timedelta(seconds=30),
                finished_at=now - timedelta(seconds=5),
                created_by=user.id)
            db.add_all([dua_sesi, satu_sesi])
            await db.commit()
            ids = {"user": user.id, "olt": olt.id,
                   "dua": dua_sesi.id, "satu": satu_sesi.id}

        since = now - timedelta(seconds=60)
        async with SessionLocal() as db:
            # Ada bukti sesi: job dua sesi selesai di jendela ini.
            assert await job_repo.exists_cli_job_finished_since(
                db, ids["olt"], 999999, since)
            # Tanpa job dua sesi (dikecualikan tipenya), job satu
            # sesi yang ditolak tidak membuktikan sesi apa pun.
            assert not await job_repo.exists_cli_job_finished_since(
                db, ids["olt"], 999999, since,
                exclude_types=("authorize_onu",))
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(Job).where(
                    Job.id.in_([ids["dua"], ids["satu"]])))
                await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
                await db.execute(delete(User).where(User.id == ids["user"]))
                await db.commit()


# ------------------------------------------------- penjaga bug 2026-12-02

def test_penjaga_bug_2026_12_02():
    from app.drivers.zte_c320 import (
        PHASE_STATE_TO_STATUS, _decode_onu_rx_dbm, phase_state_to_status,
    )

    for raw in (0, 1, 2, 3, 4, 5, 6, 99, None, "x"):
        assert phase_state_to_status(raw) in (
            set(PHASE_STATE_TO_STATUS.values()) | {"unknown"})
    value = _decode_onu_rx_dbm(2500)
    assert isinstance(value, float)


# ------------------------------------------------------------------- D233-1

_STANZA_MNG_SEHAT = (
    "pon-onu-mng gpon-onu_1/2/3:46\n"
    "  flow 1 switch switch_0/1\n"
    "  flow mode 1 tag-filter vlan-filter untag-filter discard\n"
    "  flow 1 pri 0 vlan 15\n"
    "  gemport 1 flow 1\n"
    "  switchport-bind switch_0/1 iphost 1\n"
    "  ip-host 1 dhcp-enable enable\n"
    "  vlan-filter-mode iphost 1 tag-filter vlan-filter untag-filter discard\n"
    "  vlan-filter iphost 1 pri 0 vlan 15\n"
    "  security-mgmt 998 state enable mode forward ingress-type lan protocol web\n"
    "!\n"
)


def test_flow1_stanza_sehat_dengan_baris_switch_terbaca():
    from app.drivers.onu_report import _flow_vlan_map, flow1_unreadable

    # Kode lama: baris switch membuat flow 1 berkonflik,
    # flow1_unreadable True dan peta flow kosong.
    assert flow1_unreadable(_STANZA_MNG_SEHAT) is False
    assert _flow_vlan_map(_STANZA_MNG_SEHAT) == ({1: 15}, set())


def test_flow1_switch_saja_tanpa_entri_pri_bukan_unreadable():
    from app.drivers.onu_report import flow1_unreadable

    # Flow 1 tanpa entri pri/vlan: VLAN WAN memang tidak ada,
    # sinkron boleh mengosongkan kolom lama.
    stanza = _STANZA_MNG_SEHAT.replace("  flow 1 pri 0 vlan 15\n", "")
    assert flow1_unreadable(stanza) is False


def test_flow1_pri_terpotong_tetap_unreadable():
    from app.drivers.onu_report import flow1_unreadable

    stanza = _STANZA_MNG_SEHAT.replace(
        "flow 1 pri 0 vlan 15", "flow 1 pri 0 vlan")
    assert flow1_unreadable(stanza) is True
    stanza = _STANZA_MNG_SEHAT.replace(
        "flow 1 pri 0 vlan 15", "flow 1 pri 0 vlan 15 token-ekstra")
    assert flow1_unreadable(stanza) is True


def test_pasangan_fallback_gemport_flow_ter_resolve():
    from app.drivers.onu_report import _host_vlan_map

    # Tanpa baris vlan-filter, host dipasangkan lewat
    # gemport->flow. Kode lama: flow 1 berkonflik karena baris
    # switch, pasangan tidak pernah ter-resolve.
    stanza = _STANZA_MNG_SEHAT.replace(
        "  vlan-filter iphost 1 pri 0 vlan 15\n", "")
    assert _host_vlan_map(stanza) == {1: 15}


# ------------------------------------------------------------------- D233-2

_IFACE_SEHAT = (
    "interface gpon-onu_1/2/3:46\n"
    "  name uji\n"
    "  tcont 1 profile 100M\n"
    "  gemport 1 tcont 1\n"
    "  service-port 1 vport 1 user-vlan 15 vlan 15\n"
    "!\n"
)


def test_running_state_stanza_sehat_terbaca():
    from app.drivers.zte_c320 import parse_onu_running_state

    _iface, mng = parse_onu_running_state(
        _IFACE_SEHAT + _STANZA_MNG_SEHAT, expected=(2, 3, 46))
    assert mng is not None
    assert mng["flow_pri_vlan"] == {1: [(0, 15)]}
    assert mng["vlan_filter"] == {1: [(0, 15)]}


@pytest.mark.parametrize("lama,baru", [
    ("flow 1 pri 0 vlan 15", "flow 1 pri 0 vlan"),
    ("vlan-filter iphost 1 pri 0 vlan 15", "vlan-filter iphost 1 pri 0 vlan"),
    ("gemport 1 flow 1", "gemport 1 flow"),
    ("flow 1 switch switch_0/1", "flow 1 switch"),
    ("switchport-bind switch_0/1 iphost 1", "switchport-bind switch_0/1 iphost"),
    ("ip-host 1 dhcp-enable enable", "ip-host 1"),
    ("security-mgmt 998 state enable mode forward ingress-type lan protocol web",
     "security-mgmt 1 state enable"),
    ("flow mode 1 tag-filter vlan-filter untag-filter discard", "flow mode 1"),
])
def test_running_state_baris_terpotong_tidak_terbaca(lama, baru):
    from app.drivers.zte_c320 import parse_onu_running_state

    # Kode lama: baris terpotong dilewati findall, keadaan mng
    # terbaca tanpa entri itu sehingga pencabutannya tidak
    # pernah terkirim builder upsert.
    stanza = _STANZA_MNG_SEHAT.replace(lama, baru)
    _iface, mng = parse_onu_running_state(
        _IFACE_SEHAT + stanza, expected=(2, 3, 46))
    assert mng is None


def test_upsert_mencabut_vlan_lama_dari_keadaan_terbaca():
    from app.drivers.zte_c320 import parse_onu_running_state
    from app.drivers.zte_onu_actions import build_wan_vlan_upsert

    iface, mng = parse_onu_running_state(
        _IFACE_SEHAT + _STANZA_MNG_SEHAT, expected=(2, 3, 46))
    cmds = build_wan_vlan_upsert(
        2, 3, 46, new_vlan=20, old_vlan=15,
        iface_state=iface, mng_state=mng)
    assert "no flow 1 pri 0 vlan 15" in cmds
    assert "no vlan-filter iphost 1 pri 0 vlan 15" in cmds


# ------------------------------------------------------------------- D233-3

def test_serial_label_varian_firmware_terbaca():
    from app.drivers.onu_report import parse_detail_serial

    # Kode lama: varian label menjawab None (legacy berbasis
    # posisi) padahal label serialnya ada.
    assert parse_detail_serial("Serial number: HWTC12345678") == "HWTC12345678"
    assert parse_detail_serial("Serial Number: HWTC12345678") == "HWTC12345678"
    assert parse_detail_serial("ONU Serial number: HWTC12345678") == "HWTC12345678"
    assert parse_detail_serial("  serial   number : HWTC12345678") == "HWTC12345678"


def test_serial_label_ada_nilai_rusak_tidak_terverifikasi():
    from app.drivers.onu_report import parse_detail_serial

    # Label ada tetapi nilai kosong/rusak/berkonflik: "" (tidak
    # terverifikasi), bukan None (legacy).
    assert parse_detail_serial("Serial Number:") == ""
    assert parse_detail_serial("Serial Number: bukan-serial") == ""
    assert parse_detail_serial(
        "Serial Number: HWTC12345678\nSerial Number: ZTEGC1234567") == ""
    # Label benar-benar absen tetap None (legacy).
    assert parse_detail_serial("Phase state: working") is None


# ------------------------------------------------------------------- D233-4

def test_tegangan_nol_sentinel_tidak_diketahui():
    from app.drivers.zte_c320 import _parse_onu_detail_info

    detail = _parse_onu_detail_info(
        "Phase state: working\nSupply voltage: 0.00\nTemperature: 43.5\n")
    # Kode lama: voltage_v 0.0 menimpa bacaan sah tersimpan.
    assert detail.voltage_v is None
    assert detail.temperature_c == 43.5
    detail = _parse_onu_detail_info(
        "Phase state: working\nSupply voltage: 3.28\n")
    assert detail.voltage_v == 3.28


# ------------------------------------------------------------------- D233-5

def test_redaksi_password_default_tertutup():
    from app.drivers.errors import redact_secrets

    # Kode lama: nilai persis "default" lolos untuk semua kata
    # kunci, termasuk slot password PPPoE sungguhan.
    out = redact_secrets("pppoe 1 nat enable user bob password default")
    assert "default" not in out
    assert redact_secrets("secret default") == "secret <REDACTED>"
    assert redact_secrets("token default") == "token <REDACTED>"
    # Bentuk kata kunci device "key default" tetap terbaca.
    assert redact_secrets(
        "ssid auth wpa wifi_0/1 key default") == \
        "ssid auth wpa wifi_0/1 key default"
    assert redact_secrets("key abc12345") == "key <REDACTED>"


# ------------------------------------------------------------------- D233-6

def test_wifi_clear_katalog_mengaku_parsial():
    from app.drivers.zte_onu_actions import SUPPORTED_KINDS

    writes, note = SUPPORTED_KINDS["wifi-clear"]
    assert writes is True
    assert note is not None and "old WPA auth/key" in note


async def test_wifi_clear_sukses_mengaku_reset_parsial(monkeypatch):
    from contextlib import asynccontextmanager

    from app.drivers.types import DriverResult
    from app.services import onu_action_service as oas

    onu = SimpleNamespace(
        id=46, olt_id=8, serial_number="HWTC12345678",
        config_state="success", config_method="omci", wan_vlan=15,
        pon_port_id=2, onu_index=46,
        deleted_at=None, tr069_profile_id=None, genieacs_device_id=None,
        port_configs={"wifi": {"1": {"enabled": True, "mode": "lan",
                                     "vlan_id": 15, "allowed_vlans": [],
                                     "ssid": "Rumah", "auth_mode": "wpa2"}}},
        onu_type_id=None, onu_type=None)
    pon = SimpleNamespace(slot=2, port=3)
    olt = SimpleNamespace(id=8, deleted_at=None, is_active=True,
                          vendor="zte", host="192.0.2.1",
                          cli_port=22, snmp_port=161)

    async def fake_onu_pon(_db, _id, _user):
        return onu, pon

    async def fake_lock(_db, _id, attempts):
        return onu

    async def fake_identity(_db, _kind, _onu, _body, _target, _olt):
        return None

    async def fake_log(*_a, **_kw):
        return None

    class FakeDriver:
        async def run_onu_commands(self, commands):
            return DriverResult(
                success=True, raw_command=" ; ".join(commands),
                raw_output="ok")

    @asynccontextmanager
    async def fake_cli_lock(_dkey):
        yield True

    class _Db:
        async def get(self, model, _id, **_kw):
            return olt if model.__name__ == "Olt" else None

        async def scalar(self, *_a, **_kw):
            if _a and "jobs" in str(_a[0]):
                return None
            return onu

        async def commit(self):
            return None

        async def rollback(self):
            return None

    monkeypatch.setattr(oas, "_onu_and_pon", fake_onu_pon)
    monkeypatch.setattr(oas, "_lock_onu_row", fake_lock)
    monkeypatch.setattr(oas, "_identity_conflict", fake_identity)
    monkeypatch.setattr(oas, "log_activity", fake_log)
    monkeypatch.setattr(oas.onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(oas, "olt_cli_lock", fake_cli_lock)
    monkeypatch.setattr("app.drivers.factory.build_driver",
                        lambda _olt: FakeDriver())
    user = SimpleNamespace(id=1, role="admin")
    out = await oas.run_action(
        _Db(), onu.id, "wifi-clear", {"confirm": True, "port": 1}, user,
        via_job=True)
    assert out["ok"] is True
    # Kode lama: detail "OK" polos; kunci WPA lama stays active
    # tanpa pengakuan apa pun.
    assert "old WPA auth/key" in out["detail"]
    assert "stays active" in out["detail"]


# ------------------------------------------------------------------- C233-2

async def test_olt_terhapus_selagi_job_baca_berjalan_dibatalkan(monkeypatch):
    from app.core.exceptions import OltDeletedDuringJob
    from app.worker import main as worker_main

    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=11, job_type="sync_olt_metrics", status="running",
        started_at=token, created_at=now, created_by=None,
        onu_id=None, olt_id=8, attempts=1, max_attempts=3,
        first_claimed_at=now, payload={})
    olt = SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="192.0.2.8",
        cli_port=23, snmp_port=161)
    captured: dict = {}

    class _RunDb:
        async def get(self, model, _id, populate_existing=False):
            if model is Job:
                return job
            if model is Olt:
                return olt
            return None

        async def scalar(self, *_a, **_kw):
            return None

        async def execute(self, *_a, **_kw):
            return SimpleNamespace(rowcount=0, first=lambda: None,
                                   scalars=lambda: SimpleNamespace(
                                       first=lambda: None, all=lambda: []))

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class _SessionCtx:
        async def __aenter__(self):
            return _RunDb()

        async def __aexit__(self, *_exc):
            return False

    async def fake_lock(_db, _olt_id, timeout_ms=None):
        # Job baca lanjut tanpa kunci OLT (kunci dipegang
        # transaksi hapus yang belum commit).
        return olt, False

    async def fake_hb(_job_id, stop, _token):
        await stop.wait()

    async def fake_execute(*_a, **_kw):
        raise OltDeletedDuringJob("OLT terhapus")

    async def fake_cancel(_db, fresh, reason, started_at=None):
        captured["cancelled"] = (fresh.id, started_at, reason)
        return True

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCtx())
    monkeypatch.setattr(worker_main.olt_repo, "try_lock_olt", fake_lock)
    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_hb)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
    monkeypatch.setattr(worker_main.job_repo, "cancel_claimed", fake_cancel)
    await worker_main.run_job(11, 8, token)
    # Kode lama: cabang hanya log+return, job tertinggal running
    # sampai stale-release.
    assert captured["cancelled"][0] == 11
    assert captured["cancelled"][1] == token


# ------------------------------------------------------------------- C233-3

async def test_job_catch_up_date_membawa_tenggang_misfire():
    from app.worker import schedules

    scheduler = schedules.start_scheduler()
    try:
        # enqueue_missed_daily_backup kini terdaftar dua kali
        # (date boot + interval per jam, putaran 266 C3): yang
        # dinilai tenggangnya adalah job date sekali jalannya.
        by_func = {}
        for job in scheduler.get_jobs():
            if type(job.trigger).__name__ == "DateTrigger":
                by_func[job.func.__name__] = job
        for name in ("ensure_activity_log_partitions",
                     "enqueue_missed_daily_backup", "catch_up_purges"):
            assert by_func[name].misfire_grace_time == 3600, name
    finally:
        scheduler.shutdown(wait=False)


# ------------------------------------------------------------------- C233-4

def test_anti_tumpuk_per_target_payload():
    from app.services import job_service

    assert job_service.PAYLOAD_SINGLE_ACTIVE["set_vlan_ports"] == "vlan_db_id"
    assert job_service.PAYLOAD_SINGLE_ACTIVE["set_port_config"] == "port"
    assert job_service.PAYLOAD_SINGLE_ACTIVE["push_speed_profile"] == \
        "speed_profile_id"
    for job_type in ("set_vlan_ports", "set_port_config", "push_speed_profile"):
        assert job_type not in job_service.OLT_LEVEL_SINGLE_ACTIVE


async def test_enqueue_target_lain_tidak_409_palsu(monkeypatch):
    from app.core.exceptions import ConflictError
    from app.services import job_service

    olt = SimpleNamespace(id=31, deleted_at=None, is_active=True)
    locks: list = []
    payload_checks: list = []

    class _Db:
        def __init__(self):
            self._pending = []

        async def get(self, model, _id, **_kw):
            return olt if model.__name__ == "Olt" else None

        async def scalar(self, *_a, **_kw):
            return 31

        def add(self, obj):
            self._pending.append(obj)

        def begin_nested(self):
            class _Ctx:
                async def __aenter__(self):
                    return None

                async def __aexit__(self, *_e):
                    return False
            return _Ctx()

        async def flush(self):
            for obj in self._pending:
                obj.id = 999

        async def rollback(self):
            pass

    async def fake_lock(_db, olt_id, job_type, discriminator=None):
        locks.append((olt_id, job_type, discriminator))

    async def fake_payload_active(_db, _olt_id, _job_type, key, value):
        payload_checks.append((key, value))
        # VLAN 100 sedang aktif; target lain bebas.
        return 777 if value == 100 else None

    async def fake_olt_active(_db, _olt_id, _job_type):
        return 777

    monkeypatch.setattr(job_service, "_single_active_xact_lock", fake_lock)
    monkeypatch.setattr(job_service.job_repo, "active_id_for_olt_payload",
                        fake_payload_active)
    monkeypatch.setattr(job_service.job_repo, "active_id_for_olt",
                        fake_olt_active)

    # Target berbeda (VLAN 200) tidak ditolak walau VLAN 100 aktif.
    job = await job_service.enqueue(
        _Db(), "set_vlan_ports", olt_id=31,
        payload={"vlan_db_id": 200, "ports": [], "removed_ports": []})
    assert job.id == 999
    assert payload_checks == [("vlan_db_id", 200)]
    assert locks[-1] == (31, "set_vlan_ports", 200)

    # Target sama tetap konflik dengan id job aktifnya.
    with pytest.raises(ConflictError) as excinfo:
        await job_service.enqueue(
            _Db(), "set_vlan_ports", olt_id=31,
            payload={"vlan_db_id": 100, "ports": [], "removed_ports": []})
    assert excinfo.value.extra == {"active_job_id": 777}

    # Diskriminator absen: jatuh ke anti-tumpuk per-OLT penuh.
    with pytest.raises(ConflictError):
        await job_service.enqueue(_Db(), "set_port_config", olt_id=31)
    assert locks[-1] == (31, "set_port_config", None)


# ------------------------------------------------------------------- C233-5

async def test_mark_failed_pending_mengosongkan_jangkar_penundaan():
    class _Db:
        def __init__(self):
            self.stmts = []

        async def execute(self, stmt):
            self.stmts.append(stmt)
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            pass

        async def rollback(self):
            pass

        async def scalar(self, *_a, **_kw):
            return None

    now = datetime.now(UTC)
    job = SimpleNamespace(
        id=7, job_type="set_onu_vlan", onu_id=None, attempts=1,
        max_attempts=3, started_at=now, status="running",
        first_claimed_at=now - timedelta(minutes=90),
        handler_started_at=now)
    assert await job_repo.mark_failed(_Db(), job, "gagal sungguhan") is True
    assert job.status == "pending"
    # Kode lama: jangkar percobaan gagal ini ikut menghabiskan
    # anggaran absolut 2 jam percobaan berikutnya.
    assert job.first_claimed_at is None


async def test_stale_release_mengosongkan_jangkar_penundaan():
    class _Db:
        def __init__(self):
            self.stmts = []

        async def execute(self, stmt):
            self.stmts.append(stmt)
            return SimpleNamespace(rowcount=1, all=lambda: [])

        async def commit(self):
            pass

        async def rollback(self):
            pass

        async def scalar(self, *_a, **_kw):
            return None

    db = _Db()
    await job_repo.release_stale_locks(db, timedelta(minutes=5))
    sqls = [_compiled(s) for s in db.stmts]
    # Cabang orphaned dan requeued mengosongkan first_claimed_at;
    # cabang exhausted (terminal) tidak perlu.
    clearing = [s for s in sqls if "first_claimed_at=NULL" in s.replace(" ", "")]
    assert len(clearing) >= 2
