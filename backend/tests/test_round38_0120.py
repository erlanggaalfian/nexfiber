"""Putaran 38 (E-02 + audit C/D): koneksi pool DB is not tertahan
selama I/O device, dan task ACS reboot/reset pabrik idempoten
terhadap retry.

E-02: read_live/read_sample mengakhiri transaksi resolusi sebelum
SNMP, list_interfaces mengambil backup config_text dan mengakhiri
transaksi sebelum CLI, derive TR-069 mengakhiri transaksi sebelum
HTTP NBI. Fake sesi menandai transaksi terbuka saat query resolusi
berjalan (meniru SELECT yang membuka transaksi) dan mock I/O
mencatat keadaan transaksi saat I/O dimulai: on kode lama I/O
melihat transaksi masih terbuka, on kode baru sudah tertutup.

Audit D: POST task ACS yang timeout ambigu (task sudah created NBI,
respons klien hilang) is not boleh digandakan retry job untuk
reboot/reset pabrik; task pending bernama sama di NBI berarti
perintah sudah terantre.
"""

from types import SimpleNamespace

import httpx
import pytest

from app.drivers.types import InterfaceStatus
from app.models.user import User
from app.services import genieacs_service as acs
from app.services import olt_service, onu_traffic_service as svc, tr069_service


class Counter64(int):
    """Berperan sebagai tipe pysnmp Counter64 (deteksi lebar counter)."""


def _user() -> User:
    u = User(username="t38", full_name="t", password_hash="x", role="superadmin")
    u.id = 1
    return u


class _TxnDb:
    """Sesi palsu yang memodelkan transaksi: query resolusi membukanya,
    commit menutupnya. I/O device mencatat keadaannya."""

    def __init__(self):
        self.in_txn = False
        self.events: list[str] = []

    async def commit(self):
        self.events.append("commit")
        self.in_txn = False

    async def get(self, _model, _pk):
        self.events.append("get")
        self.in_txn = True
        return SimpleNamespace(value={
            "enabled": True, "nbi_url": "http://127.0.0.1:7559",
            "cwmp_url": "http://127.0.0.1:7547"})

    async def scalar(self, stmt):
        # Penjaga kepemilikan device (putaran 316): probe
        # pemegang/hitungan ambiguitas atas onus menjawab
        # tidak ada pemegang lain dan tepat satu ONU.
        sql = str(stmt).lower()
        if "onus" in sql:
            return 1 if "count" in sql else None
        # Putaran 276: get_settings membaca kolom value saja; muat
        # kolom driver OLT juga lewat scalar (dict diabaikan
        # build_driver palsu, objek gerbang yang dipakai).
        self.events.append("get")
        self.in_txn = True
        return {"enabled": True, "nbi_url": "http://127.0.0.1:7559",
                "cwmp_url": "http://127.0.0.1:7547"}

    async def execute(self, _stmt):
        self.events.append("backup")
        self.in_txn = True

        class _R:
            def scalar_one_or_none(self):
                return None

            def first(self):
                return None

        return _R()


# ------------------------------------------------------------- E-02 LIVE

def _patch_traffic(monkeypatch, db: _TxnDb, seen: list[bool]):
    async def get_traffic_target(_db, _serial, _scope):
        db.events.append("resolve")
        db.in_txn = True  # SELECT resolusi membuka transaksi
        return (42, "TEST0001", 11, 1, 1, 6, "192.0.2.10", 161,
                b"enc", True, None, "2c")

    monkeypatch.setattr(
        "app.repositories.onu_repo.get_traffic_target", get_traffic_target)
    monkeypatch.setattr(svc, "decrypt_credential", lambda _b, _label=None: "public")
    monkeypatch.setattr(svc, "LIVE_COLD_READ_GAP_S", 0.0)
    calls: dict[str, int] = {}

    async def fake_get(_self, oid):
        seen.append(db.in_txn)
        # Daun serial posisi (putaran 103): verifikasi serial
        # sebelum counter dijawab sebagai traffic ONU ini.
        if oid.startswith(svc.OID_ONU_SERIAL):
            return "TEST0001"
        calls[oid] = calls.get(oid, 0) + 1
        return Counter64(1000 + calls[oid] * 8)

    async def fake_walk(_self, _base, stop_oid=None):  # pragma: no cover
        seen.append(db.in_txn)
        return []

    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.get", fake_get)
    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.bulkwalk", fake_walk)
    svc._sample_cache.clear()
    svc._sample_locks.clear()
    svc._live_cache.clear()
    svc._live_locks.clear()
    svc._live_prev.clear()
    svc._leaf_unsupported.clear()


@pytest.mark.asyncio
async def test_read_live_melepas_db_sebelum_snmp(monkeypatch):
    db, seen = _TxnDb(), []
    _patch_traffic(monkeypatch, db, seen)
    sample = await svc.read_live(db, "TEST0001", user=_user())
    assert seen, "SNMP is not pernah dipanggil"
    assert seen == [False] * len(seen), (
        f"transaksi DB masih terbuka saat SNMP dimulai: {seen}")
    assert db.events.index("commit") < len(db.events)
    assert sample.serial_number == "TEST0001"
    assert sample.download_bps is not None


@pytest.mark.asyncio
async def test_read_sample_melepas_db_sebelum_snmp(monkeypatch):
    db, seen = _TxnDb(), []
    _patch_traffic(monkeypatch, db, seen)
    sample = await svc.read_sample(db, "TEST0001", user=_user())
    assert seen and seen == [False] * len(seen)
    assert sample.serial_number == "TEST0001"


# ------------------------------------------------------- E-02 Interfaces

@pytest.mark.asyncio
async def test_list_interfaces_commit_sebelum_cli(monkeypatch):
    # Cache koalesensi putaran 44: bersihkan supaya tes ini benar
    # mengukur bacaan live, bukan hasil cache tes sebelumnya.
    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    db = _TxnDb()
    seen: list[bool] = []

    async def fake_get_olt(_db, olt_id, _user):
        db.events.append("resolve")
        db.in_txn = True
        return SimpleNamespace(id=olt_id, name="OLT-TEST", is_active=True)

    class Driver:
        async def fetch_interfaces(self, force=False):
            db.events.append("fetch")
            seen.append(db.in_txn)
            # Stanza dibaca live oleh driver (2026-12-08), bukan
            # digabungkan service dari cadangan konfigurasi.
            return [InterfaceStatus(name="xgei_1/19/1", link="up",
                                    description="uplink-a",
                                    tagged_vlans="1,15,100",
                                    actual_speed_mbps=10000)]

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "build_driver", lambda _olt: Driver())
    out = await olt_service.list_interfaces(db, 8, _user())
    assert seen == [False], "transaksi DB masih terbuka saat CLI dimulai"
    assert db.events.index("commit") < db.events.index("fetch")
    assert out.items[0].name == "xgei_1/19/1"
    assert out.items[0].description == "uplink-a"
    assert out.items[0].tagged_vlans == "1,15,100"
    assert out.items[0].actual_speed_mbps == 10000


# ---------------------------------------------------------- E-02 derive

def _ppp_device() -> dict:
    def v(x):
        return {"_value": x}

    ppp = {
        "Name": v("Internet_PPPoE"), "Username": v("user@x"),
        "ConnectionStatus": v("Connected"), "ConnectionType": v("IP_Routed"),
        "ExternalIPAddress": v("172.29.1.9"), "X_HW_VLAN": v(15),
    }
    return {"_id": "dev1", "InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": ppp}}},
    }}}}


@pytest.mark.asyncio
async def test_derive_melepas_db_sebelum_http_nbi(monkeypatch):
    db = _TxnDb()
    db.in_txn = True  # query detail sebelum derive sudah membuka transaksi
    seen: list[bool] = []
    device = _ppp_device()

    class FakeClient:
        def __init__(self, _base):
            pass

        async def get_device(self, _device_id, **_kw):
            seen.append(db.in_txn)
            return device

        def serial_matches(self, _serial, _raw):
            return True

        def ip_matches(self, _ip, _raw):
            return False

    monkeypatch.setattr(acs, "GenieAcsClient", FakeClient)
    onu = SimpleNamespace(
        id=7, serial_number="TEST0001", genieacs_device_id="dev1",
        ip_address="10.0.0.5")
    derived = await tr069_service.derive_wan_modes(db, onu)
    assert seen == [False], (
        f"transaksi DB masih terbuka saat HTTP NBI dimulai: {seen}")
    assert derived["wan_mode"] == "pppoe"
    assert derived["pppoe_username"] == "user@x"
    assert onu.genieacs_device_id == "dev1"


@pytest.mark.asyncio
async def test_derive_acs_mati_tetap_none(monkeypatch):
    db = _TxnDb()

    class DeadClient:
        def __init__(self, _base):
            pass

        async def get_device(self, _device_id, **_kw):
            raise acs.AcsError("NBI is not terjangkau")

        def serial_matches(self, _serial, _raw):
            return False

        def ip_matches(self, _ip, _raw):
            return False

    monkeypatch.setattr(acs, "GenieAcsClient", DeadClient)
    onu = SimpleNamespace(
        id=7, serial_number="TEST0001", genieacs_device_id="dev1",
        ip_address=None)
    assert await tr069_service.derive_wan_modes(db, onu) is None


# ------------------------------------------- audit D: task ACS idempoten

def _acs_client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_factory_reset_pending_tidak_digandakan():
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[
                {"_id": "t1", "device": "dev1", "name": "factoryReset"}])
        posts.append(request)
        return httpx.Response(202, json={"_id": "t2"})

    queued = await _acs_client(handler).factory_reset("dev1")
    assert queued is True
    assert posts == [], "reset pabrik kedua terantre padahal yang pertama pending"


@pytest.mark.asyncio
async def test_reboot_pending_tidak_digandakan():
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[
                {"_id": "t1", "device": "dev1", "name": "reboot"}])
        posts.append(request)
        return httpx.Response(200, json={"_id": "t2"})

    queued = await _acs_client(handler).reboot("dev1")
    assert queued is True
    assert posts == []


@pytest.mark.asyncio
async def test_task_tanpa_pending_tetap_dikirim():
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        posts.append(request)
        return httpx.Response(202, json={"_id": "t2"})

    queued = await _acs_client(handler).factory_reset("dev1")
    assert queued is True
    assert len(posts) == 1


@pytest.mark.asyncio
async def test_daftar_task_gagal_tidak_kirim_buta():
    # Putaran 56: daftar task pending tidak terbaca bukan bukti
    # tidak ada duplikat; reboot/reset tidak dikirim buta, galat
    # sesaat diteruskan supaya job dicoba lagi.
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(500, json={})
        posts.append(request)
        return httpx.Response(200, json={"_id": "t2"})

    with pytest.raises(acs.AcsError):
        await _acs_client(handler).reboot("dev1")
    assert posts == []
