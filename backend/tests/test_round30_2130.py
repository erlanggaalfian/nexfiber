"""Putaran 30 (E Kinerja + F Tes): perbaikan jalur panas dan celah tes
perilaku putaran 28-29 yang belum teruji.

Perbaikan yang diuji di sini:
- Detail ONU: status/sinkron OLT datang dari join _onu_rows, bukan
  db.get(Olt) entitas penuh; _service_vlans only memilih 3 kolom.
- refresh_onu_detail: Value Rx non-numerik dari driver dibaca tidak
  terbaca (not ValueError yang menggagalkan job), Value di luar
  rentang fisik is not ditulis.
- /api/system/status: pending + macet satu agregat FILTER.
- splitter_onus: only kolom SplitterOnu yang dipilih.
- sync_onu_status: query job aktif dibatasi OLT-nya sendiri.
- Speed profile: hitungan ONU count() (index-only), not count(id).

Celah tes putaran 28-29 yang ditutup:
- Rekonsiliasi VPN sync_status: isolasi kegagalan per tunnel,
  route_failures, chap-sync ikut direkonsiliasi, route dipasang
  ulang tiap siklus walau status is not berubah.
- Kompensasi update/delete tunnel VPN saat helper gagal di tengah.
- Penjaga balapan inventaris: baris yang berubah selama fetch CLI
  is not ditimpa snapshot yang lebih tua.
- Batas kesehatan OLT di sync_olt_metrics (cpu/ram/temperature/uptime).
- PON capacity terlampaui: resync is not menandai failed, authorize
  awal tetap menandai.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.drivers.errors import CommandRejectedError, DriverError
from app.drivers.types import (
    OltHealth,
    OltInventory,
    OltProvisioning,
    OnuLiveDetail,
    OnuSnapshot,
    OnuStatusSample,
    PonPortInfo,
)
from app.models.onu import Onu
from app.models.olt import Olt, PonPort
from app.repositories import master_data_repo
from app.services import onu_service, sync_service
from app.services import vpn_service as vpn


# ------------------------------------------------- Detail ONU (kinerja)

class _DetailDb:
    """Fake sesi Detail ONU: db.get dilarang (jalur ini is not boleh
    lagi contains entitas Olt penuh); execute melayani _service_vlans."""

    def __init__(self):
        self.statements = []

    async def get(self, model, _id):
        raise AssertionError(f"db.get({model}) tidak boleh dipanggil jalur detail")

    async def execute(self, stmt):
        self.statements.append(stmt)
        return iter([(100, "Internet", "internet"), (200, "Mgmt", "management")])


def _detail_onu():
    onu = Onu()
    onu.id = 7
    onu.serial_number = "TEST00000007"
    onu.olt_id = 3
    onu.pon_port_id = 9
    onu.auth_type = "sn"
    onu.status = "online"
    onu.config_state = "success"
    onu.service_vlan_ids = [100, 200]
    onu.description = None
    onu.pppoe_password_enc = None
    onu.onu_mode = None
    onu.wan_mode = None
    onu.config_method = "omci"
    onu.wan_remote_access = False
    return onu


async def test_detail_onu_status_olt_dari_join_bukan_db_get():
    onu = _detail_onu()
    last_sync = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    # Bentuk baris _onu_rows kini: 13 kolom lama + status/sinkron OLT.
    row = (onu, "WNG", 1, 2, None, None, 100, None, None, None, None,
           None, None, "offline", last_sync)
    detail = await onu_service._detail_from_row(
        _DetailDb(), row, SimpleNamespace(role="user"))
    assert detail.olt_status == "offline"
    assert detail.olt_last_sync_at == last_sync
    assert detail.mgmt_vlan == 200
    assert [(v.vlan_id, v.is_management, v.in_master)
            for v in detail.service_vlans] == [(100, False, True), (200, True, True)]


def test_onu_rows_memuat_status_olt_dalam_satu_query():
    from app.repositories import onu_repo

    sql = str(onu_repo._onu_rows().compile())
    assert "olts.status" in sql
    assert "olts.last_sync_at" in sql


def test_row_bentuk_lama_tetap_sah_tanpa_status_olt():
    onu = SimpleNamespace(description=None, ip_address=None, wan_ip_address=None)
    row = onu_service._row(onu, "WNG", 1, 2, None)
    # Tanpa status OLT, kunci tidak ditulis: default skema berlaku,
    # bukan None yang ditolak validasi str OnuDetail.olt_status.
    assert "olt_status" not in row


async def test_service_vlans_hanya_memilih_tiga_kolom():
    db = _DetailDb()
    out = await onu_service._service_vlans(db, _detail_onu())
    sql = str(db.statements[0].compile())
    assert "vlans.vlan_id" in sql and "vlans.name" in sql and "vlans.type" in sql
    # Entitas penuh akan ikut memilih kolom lain (mis. is_active).
    assert "vlans.is_active" not in sql
    assert [v.vlan_id for v in out] == [100, 200]


# --------------------------------------- refresh_onu_detail: batas tulis

class _RefreshDb:
    def __init__(self, onu, pon):
        self._onu = onu
        self._pon = pon
        self.added = []

    async def get(self, model, _id):
        return self._onu if model is Onu else self._pon

    async def scalar(self, _stmt):
        return self._onu  # identitas posisi tidak berubah

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


def _refresh_onu():
    return SimpleNamespace(
        id=7, olt_id=3, pon_port_id=9, onu_index=5, serial_number="TEST00000007",
        deleted_at=None, rx_power_dbm=-22.0, tx_power_dbm=1.5,
        olt_rx_power_dbm=-24.0, temperature_c=40.0, voltage_v=3.3,
        bias_current_ma=10.0, distance_m=500, software_version="lama",
        hardware_version="lama", last_sync_at=None)


class _RefreshDriver:
    def __init__(self, detail):
        self.detail = detail

    async def fetch_onu_detail(self, _slot, _port, _index):
        return self.detail


async def test_refresh_detail_nilai_melanggar_batas_tidak_ditulis():
    onu = _refresh_onu()
    pon = SimpleNamespace(id=9, slot=6, port=1)
    detail = OnuLiveDetail(
        phase_state="working", rx_power_dbm="bukan-angka", tx_power_dbm=99.0,
        olt_rx_power_dbm=5.0, temperature_c=999.0, voltage_v=-3.0,
        distance_m=0, software_version="baru")
    job = SimpleNamespace(id=1, onu_id=7, created_by=1)
    out = await onu_service.refresh_onu_detail(
        _RefreshDb(onu, pon), job, _RefreshDriver(detail))
    # Nilai melanggar batas = tidak terbaca: kolom lama bertahan,
    # job tidak meledak, last_sync_at tidak maju tanpa Rx sah.
    assert onu.rx_power_dbm == -22.0
    assert onu.tx_power_dbm == 1.5
    assert onu.olt_rx_power_dbm == -24.0
    assert onu.temperature_c == 40.0
    assert onu.voltage_v == 3.3
    assert onu.distance_m == 500
    assert onu.last_sync_at is None
    assert onu.software_version == "baru"
    assert out["phase_state"] == "working"


async def test_refresh_detail_nilai_sah_ditulis_dan_sinkron_maju():
    onu = _refresh_onu()
    pon = SimpleNamespace(id=9, slot=6, port=1)
    detail = OnuLiveDetail(
        phase_state="working", rx_power_dbm=-21.5, tx_power_dbm=2.0,
        olt_rx_power_dbm=-23.0, temperature_c=45.0, voltage_v=3.2,
        distance_m=1234)
    job = SimpleNamespace(id=1, onu_id=7, created_by=1)
    await onu_service.refresh_onu_detail(
        _RefreshDb(onu, pon), job, _RefreshDriver(detail))
    assert onu.rx_power_dbm == -21.5
    assert onu.tx_power_dbm == 2.0
    assert onu.distance_m == 1234
    assert onu.last_sync_at is not None


# ------------------------------------------- kapasitas PON (putaran 29)

class _CapacityDb:
    def __init__(self, onu, pon, olt):
        self._by_model = {Onu: onu, PonPort: pon, Olt: olt}
        self.commits = 0

    async def get(self, model, _id):
        return self._by_model[model]

    async def scalar(self, stmt):
        # Cek bentrok dini authorize (182 C1) memilih onus.id:
        # tidak ada baris balapan pada fake ini.
        if str(stmt).startswith("SELECT onus.id"):
            return None
        # Bacaan terkunci PON/OLT (putaran 106): baris yang sama
        # dengan yang disisipkan tes lewat _by_model.
        sql = str(stmt)
        for model, obj in self._by_model.items():
            if f"FROM {model.__tablename__}" in sql:
                return obj
        return None

    async def commit(self):
        self.commits += 1

    async def flush(self):
        pass

    async def begin_nested(self):
        # Penilaian kapasitas index eksplisit kini di dalam
        # savepoint yang di-rollback untuk melepas kunci PON
        # sebelum CLI (putaran 262): fake menjawab savepoint
        # kosong, bacaan skalarnya lewat execute di bawah.
        class _Nested:
            async def rollback(self_inner):
                pass

        return _Nested()

    async def execute(self, stmt):
        sql = str(stmt)
        pon = self._by_model[PonPort]
        olt = self._by_model[Olt]
        if "FROM pon_ports" in sql:
            row = (pon.id, pon.max_onus)
        elif "FROM olts" in sql:
            row = (olt.id, olt.max_onu_per_port)
        else:
            row = None

        class _R:
            def first(self_inner):
                return row

        return _R()

    @property
    def no_autoflush(self):
        # Cek bentrok dini authorize (putaran 182 C1) berjalan di
        # bawah no_autoflush: fake menjawab konteks kosong.
        import contextlib
        return contextlib.nullcontext()


@pytest.mark.parametrize("job_type,marked_failed", [
    ("resync_onu", False),
    ("authorize_onu", True),
])
async def test_kapasitas_terlampaui_hanya_authorize_awal_yang_failed(
        monkeypatch, job_type, marked_failed):
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    onu = SimpleNamespace(id=7, olt_id=3, pon_port_id=9, onu_index=9,
                          serial_number="TEST00000007", deleted_at=None,
                          config_state="success")
    pon = SimpleNamespace(id=9, slot=6, port=1, max_onus=4)
    olt = SimpleNamespace(id=3, max_onu_per_port=128)
    db = _CapacityDb(onu, pon, olt)
    job = SimpleNamespace(id=1, onu_id=7, job_type=job_type)
    with pytest.raises(CommandRejectedError):
        await onu_service.authorize_onu(db, job, object())
    if marked_failed:
        assert onu.config_state == "failed"
        assert db.commits == 1
    else:
        # Resync ONU yang sudah jalan tidak boleh diracuni failed
        # hanya karena kapasitas PON diturunkan sesudah enqueue.
        assert onu.config_state == "success"
        assert db.commits == 0


# -------------------------------------- kesehatan OLT (putaran 29)

class _MetricsDb:
    async def execute(self, _stmt):
        class _R:
            rowcount = 0

            def __iter__(self_inner):
                return iter(())

            def scalars(self_inner):
                return iter(())

            def all(self_inner):
                return []
        return _R()

    def add(self, _obj):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass


class _HealthDriver:
    async def fetch_inventory(self):
        return OltInventory(onus=[], vlan_ids=[])

    async def fetch_optical(self, _slot, _port):
        return []

    async def fetch_health(self):
        return OltHealth(cpu_pct=150.0, ram_pct=-5.0, temperature_c=200.0,
                         uptime_seconds=-1, software_version="V2.1")

    async def list_pon_ports(self):
        return [PonPortInfo(slot=1, port=1, ifindex=268501248)]

    async def fetch_provisioning(self):
        return OltProvisioning(onus=[], profiles=[])


async def test_kesehatan_olt_di_luar_batas_tidak_ditulis():
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None,
                          cpu_pct=None, ram_pct=None, temperature_c=None,
                          uptime_seconds=None, software_version=None,
                          cards=[], uplink_ports=[])
    await sync_service.sync_olt_metrics(_MetricsDb(), olt, _HealthDriver())
    assert olt.cpu_pct is None
    assert olt.ram_pct is None
    assert olt.temperature_c is None
    assert olt.uptime_seconds is None
    assert olt.software_version == "V2.1"


# --------------------------------- penjaga balapan inventaris (putaran 29)

class _RaceOnu:
    def __init__(self):
        self.id = 41
        self.serial_number = "TEST00000041"
        self.pon_port_id = 9
        self.onu_index = 3
        self.status = "online"
        self.config_state = "success"
        self.last_sync_at = datetime(2026, 12, 4, tzinfo=UTC)
        self.last_seen_at = None
        self.onu_type = None
        self.onu_type_id = None
        self.admin_state = "enabled"
        self.name = "Nama Lama"
        self.customer_name = "Nama Lama"
        self.description = "desc lama"
        self.device_name = "Nama Lama"
        self.device_description = "desc lama"
        self.pppoe_username = None
        self.pppoe_password_enc = None
        self.wan_mode = None
        self.onu_mode = None
        self.wan_vlan = None
        self.mgmt_ip_mode = None
        self.ip_address = None
        self.wan_ip_address = None
        self.wan_remote_access = False
        self.service_port_indices = None
        self.deleted_at = None


class _RaceDb:
    def __init__(self, existing):
        self.existing = existing

    async def execute(self, stmt):
        text = str(stmt)
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter([(6, 1, 9)])

        existing = self.existing

        class _R:
            rowcount = 1

            def scalars(self_inner):
                if "FROM onus" in text:
                    return iter([existing])
                return iter(())

            def __iter__(self_inner):
                return iter(())
        return _R()

    def add(self, _obj):
        pass

    async def flush(self):
        pass

    async def commit(self):
        pass


class _RaceDriver:
    """fetch_inventory mensimulasikan job SNMP semenit yang menulis
    keadaan lebih segar selagi CLI inventaris berjalan."""

    def __init__(self, existing, mutate):
        self.existing = existing
        self.mutate = mutate

    async def fetch_inventory(self):
        if self.mutate:
            self.existing.status = "los"
            self.existing.name = "Nama Segar"
            self.existing.customer_name = "Nama Segar"
            self.existing.description = "desc segar"
            self.existing.device_name = "Nama Segar"
            self.existing.device_description = "desc segar"
        return OltInventory(
            onus=[OnuSnapshot(slot=6, port=1, onu_id=5,
                              serial_number="TEST00000041", status="online",
                              name="Nama Snapshot", description="desc snapshot")],
            vlan_ids=[], state_total=1, state_unresolved=0)


async def test_inventaris_tidak_menimpa_baris_yang_berubah_selama_fetch():
    existing = _RaceOnu()
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    out = await sync_service._adopt_inventory(
        _RaceDb(existing), SimpleNamespace(id=31), _RaceDriver(existing, True), now)
    # Status/nama/deskripsi segar dari job SNMP bertahan; posisi
    # tetap dari inventaris CLI (satu-satunya bukti posisi).
    assert existing.status == "los"
    assert existing.name == "Nama Segar"
    assert existing.description == "desc segar"
    assert existing.onu_index == 5
    assert existing.last_sync_at == now
    assert out["names_adopted"] == 0
    assert out["descriptions_adopted"] == 0


async def test_inventaris_mengadopsi_snapshot_bila_tidak_ada_balapan():
    existing = _RaceOnu()
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    out = await sync_service._adopt_inventory(
        _RaceDb(existing), SimpleNamespace(id=31), _RaceDriver(existing, False), now)
    assert existing.status == "online"
    assert existing.name == "Nama Snapshot"
    assert existing.onu_index == 5
    assert out["names_adopted"] == 1


# --------------------------------------- rekonsiliasi VPN (putaran 29)

def _status_log(tmp_path, clients):
    lines = ["TITLE,OpenVPN"]
    for cn, tip in clients:
        lines.append(f"CLIENT_LIST,{cn},203.0.113.9:1234,{tip},,100,200")
    lines.append("END")
    log = tmp_path / "openvpn-status.log"
    log.write_text("\n".join(lines) + "\n")
    return log


class _VpnDb:
    def __init__(self, tunnels):
        self.tunnels = tunnels
        self.committed = False
        self.rolled_back = False
        self.deleted = []

    async def execute(self, _stmt):
        tunnels = self.tunnels

        class _Scalars:
            def all(self_inner):
                return list(tunnels)

            def __iter__(self_inner):
                return iter(tunnels)

        class _R:
            def scalars(self_inner):
                return _Scalars()

            def all(self_inner):
                # Cek overlap route (putaran 67) memilih kolom
                # (id, username, routes) lewat .all().
                return [(t.id, t.username, t.routes) for t in tunnels]

        return _R()

    async def get(self, _model, tunnel_id):
        return next((t for t in self.tunnels if t.id == tunnel_id), None)

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True

    async def delete(self, tunnel):
        self.deleted.append(tunnel)


def _tunnel(tid, username, tip, routes=None, status="disconnected"):
    return SimpleNamespace(
        id=tid, username=username, status=status, client_ip=None,
        tunnel_ip=tip if status == "connected" else None,
        last_seen_at=None, routes=routes or [], password_enc=b"x",
        cert_issued_at=None, created_by=1)


async def test_sync_status_kegagalan_satu_tunnel_tidak_menghentikan_lain(
        monkeypatch, tmp_path):
    t1 = _tunnel(1, "mikrotik-1", "10.198.198.2", ["10.9.0.0/24"])
    t2 = _tunnel(2, "mikrotik-2", "10.198.198.3", ["10.10.0.0/24"])
    monkeypatch.setattr(vpn, "STATUS_LOG", _status_log(
        tmp_path, [("mikrotik-1", "10.198.198.2"), ("mikrotik-2", "10.198.198.3")]))
    monkeypatch.setattr(vpn, "decrypt_credential", lambda _x, _label=None: "rahasia")
    calls = []

    async def fake_run(args, *, stdin=None):
        calls.append((args, stdin))
        if "route" in args and args[-1] == "10.198.198.2":
            raise DriverError("helper route gagal")

    monkeypatch.setattr(vpn, "_run", fake_run)
    db = _VpnDb([t1, t2])
    out = await vpn.sync_status(db)
    assert out["connected"] == 2
    assert out["route_failures"] == ["mikrotik-1"]
    # Tunnel sehat tetap direkonsiliasi penuh (route + CCD + chap).
    assert any("route" in a and a[-1] == "10.198.198.3" for a, _ in calls)
    assert any("ccd-write" in a and a[-1] == "mikrotik-2" for a, _ in calls)
    assert any("chap-sync" in a for a, _ in calls)
    assert db.committed


async def test_sync_status_route_dipasang_ulang_tiap_siklus(monkeypatch, tmp_path):
    # Status dan IP tidak berubah: rekonsiliasi tetap memasang route
    # + CCD supaya divergensi helper sembuh sendiri (putaran 29).
    t = _tunnel(1, "mikrotik-1", "10.198.198.2", ["10.9.0.0/24"], status="connected")
    monkeypatch.setattr(vpn, "STATUS_LOG", _status_log(
        tmp_path, [("mikrotik-1", "10.198.198.2")]))
    monkeypatch.setattr(vpn, "decrypt_credential", lambda _x, _label=None: "rahasia")
    calls = []

    async def fake_run(args, *, stdin=None):
        calls.append(args)

    monkeypatch.setattr(vpn, "_run", fake_run)
    out = await vpn.sync_status(_VpnDb([t]))
    assert out["route_failures"] == []
    assert any("route" in a and "replace" in a for a in calls)
    assert any("ccd-write" in a for a in calls)


async def test_sync_status_kegagalan_chap_sync_dilaporkan(monkeypatch, tmp_path):
    t = _tunnel(1, "mikrotik-1", "10.198.198.2", [])
    monkeypatch.setattr(vpn, "STATUS_LOG", _status_log(
        tmp_path, [("mikrotik-1", "10.198.198.2")]))
    monkeypatch.setattr(vpn, "decrypt_credential", lambda _x, _label=None: "rahasia")

    async def fake_run(args, *, stdin=None):
        if "chap-sync" in args:
            raise DriverError("chap gagal")

    monkeypatch.setattr(vpn, "_run", fake_run)
    out = await vpn.sync_status(_VpnDb([t]))
    assert out["route_failures"] == ["chap-sync"]
    assert t.status == "connected"  # status tetap tersinkron


async def test_update_tunnel_gagal_di_tengah_mengembalikan_keadaan_lama(monkeypatch):
    t = _tunnel(1, "mikrotik-1", "10.198.198.2", ["10.9.0.0/24"], status="connected")
    db = _VpnDb([t])
    monkeypatch.setattr(vpn, "decrypt_credential", lambda _x, _label=None: "rahasia")
    monkeypatch.setattr(vpn, "encrypt_secret", lambda _x: b"x")
    monkeypatch.setattr(vpn, "log_activity", AsyncMock())
    calls = []
    state = {"ccd_failures_left": 1}

    async def fake_run(args, *, stdin=None):
        calls.append((args, stdin))
        if "ccd-write" in args and state["ccd_failures_left"]:
            state["ccd_failures_left"] -= 1
            raise DriverError("ccd gagal")

    monkeypatch.setattr(vpn, "_run", fake_run)

    async def fake_rollback():
        db.rolled_back = True
        t.routes = ["10.9.0.0/24"]  # rollback DB mengembalikan route lama

    db.rollback = fake_rollback
    with pytest.raises(DriverError):
        await vpn.update_tunnel(db, 1, {"routes": ["10.10.0.0/24"]},
                                SimpleNamespace(id=1, role="superadmin"))
    assert db.rolled_back
    # Kompensasi: route lama dipasang ulang dan CCD lama ditulis lagi.
    compensation = calls[3:]
    assert any("route" in a and "10.9.0.0/24" in a for a, _ in compensation)
    ccd = [stdin for a, stdin in compensation if "ccd-write" in a]
    assert ccd and "iroute 10.9.0.0" in ccd[0]
    assert any("chap-sync" in a for a, _ in compensation)


async def test_delete_tunnel_gagal_sertifikat_tidak_dihapus(monkeypatch, tmp_path):
    t = _tunnel(1, "mikrotik-1", "10.198.198.2", ["10.9.0.0/24"], status="connected")
    db = _VpnDb([t])
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)
    monkeypatch.setattr(vpn, "decrypt_credential", lambda _x, _label=None: "rahasia")
    monkeypatch.setattr(vpn, "log_activity", AsyncMock())
    (tmp_path / "mikrotik-1.crt").write_text("cert")
    (tmp_path / "mikrotik-1.key").write_text("key")
    state = {"chap_failures_left": 1}

    async def fake_run(args, *, stdin=None):
        if "chap-sync" in args and state["chap_failures_left"]:
            state["chap_failures_left"] -= 1
            raise DriverError("chap gagal")

    monkeypatch.setattr(vpn, "_run", fake_run)
    with pytest.raises(DriverError):
        await vpn.delete_tunnel(db, 1, SimpleNamespace(id=1, role="superadmin"))
    assert db.rolled_back
    # Baris hidup lagi sesudah rollback: sertifikat tidak boleh hilang.
    assert (tmp_path / "mikrotik-1.crt").exists()
    assert (tmp_path / "mikrotik-1.key").exists()


async def test_delete_tunnel_sukses_sertifikat_dihapus_sesudah_commit(
        monkeypatch, tmp_path):
    t = _tunnel(1, "mikrotik-1", "10.198.198.2", [], status="connected")
    db = _VpnDb([t])
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)
    monkeypatch.setattr(vpn, "decrypt_credential", lambda _x, _label=None: "rahasia")
    monkeypatch.setattr(vpn, "log_activity", AsyncMock())
    (tmp_path / "mikrotik-1.crt").write_text("cert")
    (tmp_path / "mikrotik-1.key").write_text("key")

    async def fake_run(args, *, stdin=None):
        pass

    monkeypatch.setattr(vpn, "_run", fake_run)
    await vpn.delete_tunnel(db, 1, SimpleNamespace(id=1, role="superadmin"))
    assert db.committed
    assert not (tmp_path / "mikrotik-1.crt").exists()
    assert not (tmp_path / "mikrotik-1.key").exists()


# --------------------------------------------------- jalur panas lain

async def test_system_status_satu_query_agregat():
    from app.main import system_status
    from app.models.user import User

    now = datetime.now(UTC)
    captured = {}

    async def fake_execute(stmt):
        captured["sql"] = str(stmt.compile())
        result = MagicMock()
        result.one = MagicMock(return_value=(now, 3, 1, now))
        return result

    db = MagicMock()
    db.execute = AsyncMock(side_effect=fake_execute)
    user = User(id=1, username="uji", full_name="Uji", password_hash="x",
                role="superadmin")
    out = await system_status(SimpleNamespace(headers={}), user=user, db=db)
    assert out["jobs_pending"] == 3
    assert out["jobs_stalled"] == 1
    # Satu pernyataan total (putaran 96): heartbeat, agregat
    # FILTER, dan sinkron terakhir tidak lagi tiga round trip.
    assert db.execute.await_count == 1
    assert "FILTER" in captured["sql"].upper()


async def test_splitter_onus_hanya_kolom_tampilan():
    captured = {}

    async def fake_execute(stmt):
        captured["sql"] = str(stmt.compile())
        # Baris gabungan putaran 559: (splitter, zone, parent,
        # onu_count, onu_id, serial, name, customer, port).
        return iter([(SimpleNamespace(id=5), "Zone", None, 1, 7,
                      "TEST00000007", "A", "B", 2)])

    db = SimpleNamespace(execute=fake_execute)
    _row, onus = await master_data_repo.get_splitter_detail(
        db, 5, None, None)
    assert onus[0][4] == 2
    assert "onus.pppoe_password_enc" not in captured["sql"]
    assert "onus.port_configs" not in captured["sql"]
    assert "onus.splitter_port" in captured["sql"]


def test_speed_profile_count_memakai_count_bintang():
    from app.services import speed_profile_service

    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["sql"] = str(stmt.compile())
            return iter(())

        async def scalars(self, _stmt):
            return iter([1])

    import asyncio

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    asyncio.run(speed_profile_service.list_profiles_page(
        _Db(), None, user, include_inactive=True))
    assert "count(*)" in captured["sql"]
    assert "count(onus.id)" not in captured["sql"]


async def test_sync_status_job_aktif_dibatasi_olt_ini():
    captured = []
    onu = SimpleNamespace(id=41, onu_index=1, status="online",
                          rx_power_dbm=-20.0, olt_rx_power_dbm=-24.0,
                          last_seen_at=None, last_down_at=None,
                          last_down_reason=None)
    # ONU kedua online tetapi hilang dari sampel: kandidat
    # absent-nya membuat statement job aktif memang berjalan
    # (putaran 270 E melewati statement itu bila tidak ada
    # kandidat), dan batas olt_id-nya yang dinilai tes ini.
    absent = SimpleNamespace(id=42, onu_index=2, status="online",
                             rx_power_dbm=-20.0, olt_rx_power_dbm=-24.0,
                             last_seen_at=None, last_down_at=None,
                             last_down_reason=None,
                             serial_number="ZTEGC0000042")

    class _Db:
        async def execute(self, stmt):
            text = str(stmt)
            captured.append(text)
            if "pon_ports" in text and text.strip().lower().startswith("select") \
                    and "onus" not in text:
                return iter([(6, 1, 9)])
            if "FROM onus" in text or "JOIN onus" in text:

                class _R:
                    def __iter__(self_inner):
                        return iter([(6, 1, onu), (6, 1, absent)])
                return _R()

            class _R2:
                rowcount = 1

                def scalars(self_inner):
                    return iter(())

                def __iter__(self_inner):
                    return iter(())
            return _R2()

        def add(self, _obj):
            pass

        async def scalar(self, _stmt):
            return None

    class _Driver:
        async def fetch_onu_status(self):
            return [OnuStatusSample(slot=6, port=1, onu_id=1, status="online")]

    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)
    out = await sync_service.sync_onu_status(_Db(), olt, _Driver())
    assert out["unchanged_online"] == 1
    job_sql = [s for s in captured if "FROM jobs" in s]
    assert job_sql and "jobs.olt_id" in job_sql[0]
