"""Putaran 26: tenggat penundaan sesi, kesehatan SNMP saat CLI mati,
pembekuan tulis-balik berbasis posisi, GET murni baca, task ACS
terantre (202), dan indeks tr069_profile_id."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import SessionRefusedError
from app.drivers.zte_c320 import (
    OID_OLT_TEMPERATURE,
    OID_SYS_NAME,
    OID_SYS_UPTIME,
    ZteC320Driver,
)
from app.models.onu import Onu
from app.services import genieacs_service as acs
from app.services import onu_service, tr069_service, vpn_service
from app.worker import main as worker_main


# --- 1. tenggat penundaan sesi ----------------------------------------------

class _CaptureDb:
    def __init__(self, last_finished):
        self._last = last_finished
        self.stmt = None

    async def scalar(self, stmt):
        self.stmt = stmt
        return self._last


async def test_defer_expired_hanya_progres_nonberkala_sukses():
    now = datetime.now(UTC)
    job = SimpleNamespace(id=99, olt_id=8, created_at=now - timedelta(minutes=31))
    db = _CaptureDb(now - timedelta(minutes=5))
    assert await worker_main._defer_expired(
        db, job, worker_main.CLI_JOB_TYPES) is False
    sql = str(db.stmt.compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    # Progres berkala gagal / metrik sukses parsial tidak lagi
    # menggerakkan tenggat: query menuntut status success dan
    # mengecualikan job sinkron berkala.
    assert "'success'" in sql
    assert "sync_olt_metrics" in sql
    assert "sync_unconfigured" in sql


async def test_defer_expired_batas_absolut_dua_jam():
    now = datetime.now(UTC)
    job = SimpleNamespace(id=99, olt_id=8, created_at=now - timedelta(hours=3))
    # Progres segar sekalipun tidak menahan job melewati batas absolut.
    db = _CaptureDb(now - timedelta(minutes=1))
    assert await worker_main._defer_expired(
        db, job, worker_main.CLI_JOB_TYPES) is True


# --- 2. kesehatan SNMP saat sesi CLI failed dibuka ----------------------------

class _RefusedCli:
    async def __aenter__(self):
        raise SessionRefusedError("sesi is rejected device")

    async def __aexit__(self, *_exc):
        return False


class _HealthSnmp:
    async def bulkwalk(self, oid):
        # Baris walk nyata membawa instance: skalar MIB-2 pada .0,
        # temperature pada indeks tabelnya (putaran 113).
        if oid == OID_OLT_TEMPERATURE:
            return [(f"{oid}.1", 41.0)]
        if oid == OID_SYS_UPTIME:
            return [(f"{oid}.0", 360000)]
        if oid == OID_SYS_NAME:
            return [(f"{oid}.0", "WNG")]
        return []


async def test_fetch_health_cli_mati_snmp_tetap_terbaca():
    driver = ZteC320Driver(host="192.0.2.1", cli_username="u", cli_password="p",
                           cli_protocol="ssh", cli_port=22, snmp_community="c",
                           snmp_port=161)
    driver._open_cli = lambda: _RefusedCli()  # noqa: SLF001 - test seam
    driver._snmp = _HealthSnmp()  # noqa: SLF001 - test seam
    health = await driver.fetch_health()
    assert health.cli_read is False
    assert health.snmp_read is True
    assert health.temperature_c == 41.0
    assert health.uptime_seconds == 3600
    assert health.sys_name == "WNG"
    assert health.cards == []


# --- 3. identitas posisi jalur baca ------------------------------------------

class _FreshDb:
    def __init__(self, fresh):
        self._fresh = fresh

    async def scalar(self, _stmt):
        return self._fresh


async def test_identity_unchanged_mendeteksi_pindah_posisi():
    onu = SimpleNamespace(id=7, pon_port_id=3, onu_index=11,
                          serial_number="BDCMB1E3C820")
    identity = onu_service._position_identity(onu)
    same = SimpleNamespace(id=7, pon_port_id=3, onu_index=11,
                           serial_number="BDCMB1E3C820")
    moved = SimpleNamespace(id=7, pon_port_id=4, onu_index=11,
                            serial_number="BDCMB1E3C820")
    replaced = SimpleNamespace(id=7, pon_port_id=3, onu_index=11,
                               serial_number="BDCMB1E3C999")
    assert await onu_service._identity_unchanged(_FreshDb(same), onu, identity) is True
    assert await onu_service._identity_unchanged(_FreshDb(moved), onu, identity) is False
    assert await onu_service._identity_unchanged(_FreshDb(replaced), onu, identity) is False
    assert await onu_service._identity_unchanged(_FreshDb(None), onu, identity) is False


# --- 4. task ACS terantre (HTTP 202) ------------------------------------------

def _acs_client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


async def test_task_acs_202_terantre_200_terkirim():
    def handler(status):
        def _handler(request):
            if request.method == "GET":
                return httpx.Response(200, json=[])
            return httpx.Response(status, json={"_id": "task1"})
        return _handler

    queued = await _acs_client(handler(202)).reboot("dev1")
    assert queued is True
    sent = await _acs_client(handler(200)).reboot("dev1")
    assert sent is False


async def test_edit_ppp_202_masuk_queued_bukan_sent():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            # Verifikasi fault task putaran 110: tanpa fault.
            return httpx.Response(200, json=[])
        return httpx.Response(202, json={"_id": "task1"})

    result = await acs.edit_ppp_params(
        _acs_client(handler), "dev1", {"username": "user1"})
    assert result["sent"] == []
    assert result["queued"] == ["username"]
    assert result["failed"] == []


# --- 5. GET murni baca --------------------------------------------------------

class _NoCommitDb:
    """Db baca-saja: commit only mengakhiri transaksi baca (E-15),
    is not ada tulisan yang boleh terjadi on jalur GET ini."""

    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1

    async def get(self, _model, _pk):
        return None

    async def scalar(self, stmt):
        # Cek pemegang aktif device (putaran 274): tidak ada
        # ONU lain yang memegang device ini. Hitungan
        # ambiguitas global (putaran 316): tepat satu ONU.
        return 1 if "count" in str(stmt).lower() else None


async def test_onu_detail_tr069_tidak_commit(monkeypatch):
    # Kontrak putaran 44 E-15: transaksi baca diakhiri (commit
    # tanpa tulisan) sebelum HTTP NBI supaya koneksi pool tidak
    # ditahan ACS lambat. Putaran 72: id device terverifikasi
    # disimpan sesudah HTTP lewat UPDATE bersyarat serial (sama
    # seperti jalur derive), supaya buka panel berikutnya tidak
    # mengulang pencarian penuh; commit pertamanya tetap sebelum
    # HTTP dan tulisan hanya id terverifikasi itu.
    onu = SimpleNamespace(id=5, serial_number="BDCMB1E3C820",
                          config_method="omci", tr069_profile_id=None,
                          genieacs_device_id=None)
    raw = {"_id": "dev1", "InternetGatewayDevice": {
        "DeviceInfo": {"SerialNumber": {"_value": "BDCMB1E3C820"}}}}
    order: list[str] = []

    async def fake_scoped(_db, _onu_id, _user):
        return onu

    class _Client:
        # Bukti serial/IP untuk gerbang persist panel (291 D2)
        # memakai definisi klien asli.
        serial_matches = acs.GenieAcsClient.serial_matches
        ip_matches = acs.GenieAcsClient.ip_matches

        async def get_device(self, _device_id):
            # Verifikasi ulang keberadaan sesudah kunci device
            # (269 C6) sebelum binding disimpan.
            return raw

    async def fake_client(_db):
        return _Client()

    async def fake_verified(_client, _onu, _mgmt_ip=None, **_kw):
        order.append("http")
        return "dev1", raw

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_verified_device", fake_verified)
    db = _NoCommitDb()
    orig_commit = db.commit

    async def recording_commit():
        order.append("commit")
        await orig_commit()

    db.commit = recording_commit

    async def recording_execute(stmt):
        order.append("execute")
        sql = str(stmt)
        assert "genieacs_device_id" in sql and "serial_number" in sql
        # Guard potret metode+id putaran 214 ikut tertulis.
        assert "config_method" in sql
        return SimpleNamespace(rowcount=1)

    db.execute = recording_execute
    out = await tr069_service.onu_detail(db, 5, SimpleNamespace(role="admin"))
    assert out["device"] is not None
    assert out["acs_error"] is None
    assert order.index("commit") < order.index("http")
    # Id terverifikasi disimpan sesudah HTTP (putaran 72), commit
    # keduanya sesudah execute UPDATE bersyarat serial.
    assert order.index("http") < order.index("execute")
    assert onu.genieacs_device_id == "dev1"


class _VpnDb:
    def __init__(self, tunnels):
        self._tunnels = tunnels
        self._calls = 0

    async def execute(self, _stmt):
        tunnels = self._tunnels
        self._calls += 1
        # Putaran 324 E: agregat dan halaman satu statement;
        # baris hasil membawa (tunnel, total, connected,
        # disconnected). Semua tunnel fake terhubung di log
        # uji.
        n = len(tunnels)
        return [(t, n, n, 0) for t in tunnels]

    async def commit(self):
        raise AssertionError("GET daftar VPN is not boleh commit")


async def test_list_tunnels_murni_baca_overlay_log(monkeypatch, tmp_path):
    log = tmp_path / "openvpn-status.log"
    log.write_text(
        "TITLE,OpenVPN 2.6\n"
        "TIME,Fri Dec  4 19:00:00 2026,1796385600\n"
        "HEADER,CLIENT_LIST,Common Name,Real Address,Virtual Address,"
        "Virtual IPv6 Address,Bytes Received,Bytes Sent,Connected Since,"
        "Connected Since (time_t),Username,Client ID,Peer ID,Data Channel Cipher\n"
        "CLIENT_LIST,mikrotik-1,203.0.113.9:1194,10.198.198.5,,1024,2048,"
        "Fri Dec  4 18:00:00 2026,1796382000,mikrotik-1,1,0,AES-256-GCM\n"
        "ROUTING_TABLE,10.198.198.5,mikrotik-1,203.0.113.9:1194,"
        "Fri Dec  4 19:00:00 2026,1796385600\n"
        "END\n")
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)

    async def fake_settings(_db):
        return {"subnet": "10.198.198.0/24", "server_host": "h",
                "port": 1194, "enabled": True}

    monkeypatch.setattr(vpn_service, "get_settings", fake_settings)
    tunnel = SimpleNamespace(
        id=1, username="mikrotik-1", routes=[], status="disconnected",
        client_ip=None, tunnel_ip=None, last_seen_at=None,
        cert_issued_at=None, created_at=None, updated_at=None)
    out = await vpn_service.list_tunnels(
        _VpnDb([tunnel]), SimpleNamespace(role="admin"))
    assert out["status_log_readable"] is True
    assert out["connected"] == 1
    assert out["tunnels"][0]["status"] == "connected"
    assert out["tunnels"][0]["tunnel_ip"] == "10.198.198.5"
    # Baris DB tidak disentuh jalur baca.
    assert tunnel.status == "disconnected"
    assert tunnel.tunnel_ip is None


# --- 6. indeks tr069_profile_id ------------------------------------------------

def test_indeks_tr069_profile_ada_di_model_dan_satu_head():
    names = {ix.name for ix in Onu.__table__.indexes}
    assert "ix_onus_tr069_profile_active" in names
    # Satu head Alembic: revisi yang tidak dirujuk down_revision
    # mana pun hanya migrasi indeks ini. (Impor paket alembic dari
    # folder backend tertutup direktori alembic lokal, jadi graf
    # revisi dibaca langsung dari berkas migrasinya.)
    import re
    from pathlib import Path
    revisions, downs = set(), set()
    for path in Path("alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=\n]*=\s*["\']([^"\']+)', text, re.M)
        down = re.search(r'^down_revision[^=\n]*=\s*["\']([^"\']+)', text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    # Head bergerak tiap migrasi sah berikutnya (e2130a000013:
    # lebar rujukan profil onus; e2130a000014: job onu_mode);
    # invariantnya satu head, bukan nomornya.
    heads = revisions - downs
    assert len(heads) == 1, f"Alembic harus satu head, ditemukan {sorted(heads)}"
