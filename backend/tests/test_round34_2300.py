"""Putaran 34 (rotasi A API + B lapisan data): sisa temuan putaran 28.

Yang dikunci di sini:
- tambah port forward dari UI (fields.wan_path tanpa base_path)
  sebelumnya selalu is rejected 422 validator enqueue padahal worker
  menerimanya;
- base_path voice bebas menulis suffix voice ke subtree lain
  (menembus larangan ManagementServer jalur generik);
- index/wlan_index tanpa rentang, port di atas 65535, int di atas
  xsd:unsignedInt, field teks menerima objek/angka, bool float 1.0,
  dan Value boolean generik "banana" yang diterjemahkan worker
  jadi False diam-diam;
- kompensasi update VPN is not mencabut route baru yang sempat
  installed sebelum helper gagal, dan sertifikat hasil skrip yang
  gagal di tengah is not dibersihkan;
- Value bacaan ACS (username PPPoE, IP WAN) dan teks kesehatan OLT
  dibatasi lebar kolom sebelum ditulis.
"""

import pytest

from app.core.exceptions import DriverError, ValidationAppError
from app.services import genieacs_service as acs
from app.services import sync_service
from app.services import tr069_service as tr069
from app.services import vpn_service as vpn

_PPP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.2"
             ".WANPPPConnection.1")
_IP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")
_VOICE_BASE = ("InternetGatewayDevice.Services.VoiceService.1"
               ".VoiceProfile.1.Line.2")


def _payload(section, fields=None, **kw):
    base = {"section": section, "fields": fields or {}, "items": [],
            "wlan_index": 1, "index": 1, "base_path": None}
    base.update(kw)
    return base


# ------------------------------------------- port forward dari UI

def test_port_forward_add_via_wan_path_lolos():
    # Bentuk persis yang dikirim OnuTr069Card: wan_path di fields,
    # tanpa base_path. Sebelumnya 422 selalu.
    tr069._validate_set_params(_payload("port_forward", {
        "action": "add", "wan_path": _PPP_BASE, "description": "cctv",
        "external_port": 8080, "internal_client": "192.168.1.10",
        "internal_port": 80, "protocol": "TCP"}))


@pytest.mark.parametrize("fields", [
    {"action": "add", "wan_path": "InternetGatewayDevice.LANDevice.1",
     "external_port": 8080},
    {"action": "add", "external_port": 8080},
    # Hapus menunjuk parameter, bukan instance PortMapping.
    {"action": "delete", "path": _PPP_BASE + ".PortMapping.1.Enable"},
    {"action": "delete", "path": _PPP_BASE + ".PortMapping"},
])
def test_port_forward_tidak_sah_ditolak(fields):
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(_payload("port_forward", fields))


def test_port_forward_delete_instance_lolos():
    tr069._validate_set_params(_payload("port_forward", {
        "action": "delete", "path": _PPP_BASE + ".PortMapping.3"}))


class _FakeOnu:
    id = 7
    olt_id = 3
    config_method = "tr069"


class _FakeDb:
    async def commit(self):
        pass


class _FakeJob:
    id = 99


async def test_enqueue_port_forward_menormalkan_base_path(monkeypatch):
    seen = {}

    async def fake_scoped(db, onu_id, user):
        return _FakeOnu()

    async def fake_enqueue(db, job_type, **kw):
        seen.update(kw)
        return _FakeJob()

    monkeypatch.setattr(tr069, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(tr069, "enqueue", fake_enqueue)
    user = type("U", (), {"id": 1, "role": "superadmin"})()
    job_id = await tr069.enqueue_action(
        _FakeDb(), 7, "set-params",
        {"section": "port_forward",
         "fields": {"action": "add", "wan_path": _IP_BASE,
                    "external_port": 9000, "internal_port": 9000,
                    "internal_client": "192.168.1.5"}},
        user)
    assert job_id == 99
    assert seen["payload"]["base_path"] == _IP_BASE


async def test_refresh_path_prefix_harus_igd(monkeypatch):
    async def fake_scoped(db, onu_id, user):
        return _FakeOnu()

    async def fake_enqueue(db, job_type, **kw):
        return _FakeJob()

    monkeypatch.setattr(tr069, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(tr069, "enqueue", fake_enqueue)
    user = type("U", (), {"id": 1, "role": "superadmin"})()
    with pytest.raises(ValidationAppError):
        await tr069.enqueue_action(
            _FakeDb(), 7, "refresh",
            {"paths": ["InternetGatewayDeviceX.Evil"]}, user)


# ------------------------------------------- voice dan index

def test_voice_base_bebas_ditolak():
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(_payload(
            "voice", {"enable": False},
            base_path="InternetGatewayDevice.ManagementServer"))
    tr069._validate_set_params(_payload(
        "voice", {"enable": True}, base_path=_VOICE_BASE, index=2))
    # Tanpa base_path worker memakai Line.<index>: tetap sah.
    tr069._validate_set_params(_payload("voice", {"enable": True}, index=1))


@pytest.mark.parametrize("section,kw", [
    ("lan_port", {"index": 0}),
    ("lan_port", {"index": -2}),
    ("lan_port", {"index": 65}),
    ("lan_port", {"index": "abc"}),
    ("voice", {"index": 0}),
    ("wlan", {"wlan_index": 0}),
    ("wlan", {"wlan_index": 33}),
])
def test_index_di_luar_rentang_ditolak(section, kw):
    fields = {"enable": True} if section != "wlan" else {"ssid": "WifiKu"}
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(_payload(section, fields, **kw))


# ------------------------------------------- rentang dan tipe field

@pytest.mark.parametrize("payload", [
    _payload("port_forward", {"action": "add", "wan_path": _PPP_BASE,
                              "external_port": 65536}),
    _payload("port_forward", {"action": "add", "wan_path": _PPP_BASE,
                              "internal_port": 0}),
    _payload("security", {"telnet_port": 70000}),
    _payload("wlan", {"channel": 4_294_967_296}),
    _payload("lan_dhcp", {"lease_time": -2}),
    _payload("wlan", {"ssid": 123}),
    _payload("wlan", {"ssid": {"a": 1}}),
    _payload("ppp", {"nat": 1.0}, base_path=_PPP_BASE),
    _payload("ppp", {"username": ["x"]}, base_path=_PPP_BASE),
])
def test_field_di_luar_rentang_atau_tipe_ditolak(payload):
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(payload)


def test_field_rentang_tepi_lolos():
    tr069._validate_set_params(_payload("port_forward", {
        "action": "add", "wan_path": _PPP_BASE, "external_port": 0,
        "internal_port": 65535, "internal_client": "192.168.1.50"}))
    tr069._validate_set_params(_payload("security", {"telnet_port": 65535}))
    # -1 = lease tak terbatas (xsd:int TR-098).
    tr069._validate_set_params(_payload("lan_dhcp", {"lease_time": -1}))
    tr069._validate_set_params(_payload("ppp", {"nat": 0},
                                        base_path=_PPP_BASE))


# ------------------------------------------- generik

@pytest.mark.parametrize("item", [
    {"path": "InternetGatewayDevice.DeviceInfo.X", "value": "banana",
     "type": "xsd:boolean"},
    {"path": "InternetGatewayDevice.DeviceInfo.X", "value": 1.0,
     "type": "xsd:boolean"},
    {"path": "InternetGatewayDevice.DeviceInfo.X", "value": "kemarin",
     "type": "xsd:dateTime"},
    {"path": "InternetGatewayDevice.DeviceInfo.X", "value": "x",
     "type": "xsd:float"},
    {"path": "InternetGatewayDevice.DeviceInfo.X", "value": 4_294_967_296,
     "type": "xsd:unsignedInt"},
    {"path": "InternetGatewayDevice.DeviceInfo.X", "value": {"a": 1},
     "type": "xsd:string"},
])
def test_generic_tipe_dan_nilai_ditolak(item):
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(
            _payload("generic", items=[item]))


def test_generic_sah_lolos():
    tr069._validate_set_params(_payload("generic", items=[
        {"path": "InternetGatewayDevice.DeviceInfo.X", "value": "true",
         "type": "xsd:boolean"},
        {"path": "InternetGatewayDevice.DeviceInfo.Y",
         "value": "2026-12-04T23:00:00Z", "type": "xsd:dateTime"},
        {"path": "InternetGatewayDevice.DeviceInfo.Z", "value": -5,
         "type": "xsd:int"},
    ]))


def test_cast_bool_tidak_dikenal_gagal_jujur():
    assert acs._cast("false", "bool") is False
    assert acs._cast(1, "bool") is True
    with pytest.raises(ValueError):
        acs._cast("banana", "bool")
    with pytest.raises(ValueError):
        acs._cast(1.0, "bool")


async def test_worker_voice_base_bebas_ditolak():
    with pytest.raises(acs.AcsError):
        await acs.edit_section_params(
            object(), "dev1", "voice", {"enable": False},
            base="InternetGatewayDevice.ManagementServer")


# ------------------------------------------- batas kolom nilai ACS

def test_sanitasi_nilai_acs():
    assert tr069._as_pppoe_username("user@isp") == "user@isp"
    assert tr069._as_pppoe_username("x" * 101) is None
    assert tr069._as_pppoe_username(123) is None
    assert tr069._as_wan_ip("172.29.1.9") == "172.29.1.9"
    assert tr069._as_wan_ip("0.0.0.0") is None
    assert tr069._as_wan_ip("bukan-ip") is None
    assert tr069._as_wan_ip(None) is None


async def test_derive_wan_modes_username_kepanjangan(monkeypatch):
    def v(x):
        return {"_value": x}

    ppp = {"Name": v("1_INTERNET_R_VID_15"),
           "Username": v("u" * 150), "ConnectionStatus": v("Connected"),
           "ConnectionType": v("IP_Routed"),
           "ExternalIPAddress": v("0.0.0.0"), "X_HW_VLAN": v(15)}
    device = {"_id": "d1", "InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": ppp}}}}}}}

    class FakeClient:
        async def get_device(self, device_id):
            return device

    async def fake_resolve(db, onu, **_kw):  # putaran 38: terima release_db_before_http
        return FakeClient(), "d1", device

    monkeypatch.setattr(tr069, "_resolve_device_raw", fake_resolve)
    out = await tr069.derive_wan_modes(None, object())
    # Username kepanjangan dan IP sentinel tidak diteruskan ke
    # penulis DB Detail ONU; mode tetap terbaca jujur.
    assert out["pppoe_username"] is None
    assert out["wan_ip_address"] is None
    assert out["wan_mode"] == "pppoe"


def test_clip_kesehatan_olt():
    assert len(sync_service._clip("s" * 300, 255)) == 255
    assert len(sync_service._clip("v" * 150, 100)) == 100
    assert sync_service._clip("   ", 100) is None


# ------------------------------------------- divergensi VPN

class _Tunnel:
    def __init__(self, routes):
        self.id = 5
        self.username = "mikrotik-9"
        self.routes = list(routes)
        self.status = "connected"
        self.tunnel_ip = "10.198.198.9"
        self.password_enc = b"x"
        self.client_ip = "1.2.3.4"
        self.last_seen_at = None
        self.cert_issued_at = None
        self.created_at = None
        self.updated_at = None


class _VpnDb:
    """DB palsu yang meniru rollback: routes kembali ke keadaan
    sebelum flush percobaan ini."""

    def __init__(self, tunnel):
        self.tunnel = tunnel
        self.committed_routes = list(tunnel.routes)

    async def get(self, model, pk):
        # get_settings (cek overlap route putaran 67) membaca Setting:
        # tanpa baris pengaturan, subnet bawaan yang berlaku.
        from app.models.vpn import VpnTunnel

        return self.tunnel if model is VpnTunnel else None

    async def execute(self, _stmt):
        tunnel = self.tunnel

        class _R:
            def all(self_inner):
                return [(tunnel.id, tunnel.username, tunnel.routes)]

        return _R()

    async def flush(self):
        pass

    async def rollback(self):
        self.tunnel.routes = list(self.committed_routes)

    async def commit(self):
        self.committed_routes = list(self.tunnel.routes)


async def test_update_vpn_gagal_mencabut_route_baru(monkeypatch):
    tunnel = _Tunnel(["192.168.10.0/24"])
    db = _VpnDb(tunnel)
    calls = []
    state = {"ccd_failed": False}

    async def fake_run(args, *, stdin=None, **_kw):
        calls.append(tuple(args))
        if args[2] == "ccd-write" and not state["ccd_failed"]:
            state["ccd_failed"] = True
            raise DriverError("ccd gagal")

    async def fake_chap(db_):
        pass

    async def fake_log(db_, **kw):
        pass

    monkeypatch.setattr(vpn, "_run", fake_run)
    monkeypatch.setattr(vpn, "_sync_chap_secrets", fake_chap)
    monkeypatch.setattr(vpn, "log_activity", fake_log)
    user = type("U", (), {"id": 1, "role": "superadmin"})()
    with pytest.raises(DriverError):
        await vpn.update_tunnel(
            db, 5, {"routes": ["192.168.10.0/24", "192.168.20.0/24"]}, user)
    # Route baru sempat terpasang (route replace) lalu ccd-write
    # gagal: kompensasi wajib mencabut route baru itu eksplisit.
    assert ("sudo", vpn.HELPER, "route", "replace",
            "192.168.20.0/24", "10.198.198.9") in calls
    assert ("sudo", vpn.HELPER, "route", "del",
            "192.168.20.0/24", "10.198.198.9") in calls
    assert tunnel.routes == ["192.168.10.0/24"]


class _CreateDb:
    def __init__(self):
        self.added = None

    async def scalar(self, stmt):
        return None

    def add(self, obj):
        self.added = obj

    async def flush(self):
        self.added.id = 11

    async def rollback(self):
        pass

    async def commit(self):
        pass


async def test_create_vpn_skrip_sertifikat_gagal_dibersihkan(
        monkeypatch, tmp_path):
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)

    async def fake_run(args, *, stdin=None, **_kw):
        if args[1] == vpn.CERT_SCRIPT:
            # Skrip menulis crt lalu gagal sebelum key selesai.
            (tmp_path / "mikrotik-9.crt").write_text("crt")
            raise DriverError("skrip sertifikat gagal")

    async def fake_chap(db_):
        pass

    async def fake_log(db_, **kw):
        pass

    monkeypatch.setattr(vpn, "_run", fake_run)
    monkeypatch.setattr(vpn, "_sync_chap_secrets", fake_chap)
    monkeypatch.setattr(vpn, "log_activity", fake_log)
    user = type("U", (), {"id": 1, "role": "superadmin"})()
    with pytest.raises(DriverError):
        await vpn.create_tunnel(
            _CreateDb(),
            {"username": "mikrotik-9", "password": "rahasia1",
             "routes": []}, user)
    assert not (tmp_path / "mikrotik-9.crt").exists()


async def test_create_vpn_sertifikat_warisan_tidak_dibersihkan(
        monkeypatch, tmp_path):
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)
    (tmp_path / "mikrotik-9.crt").write_text("warisan")
    (tmp_path / "mikrotik-9.key").write_text("warisan")

    async def fake_run(args, *, stdin=None, **_kw):
        if args[2] == "ccd-write":
            raise DriverError("ccd gagal")

    async def fake_chap(db_):
        pass

    async def fake_log(db_, **kw):
        pass

    monkeypatch.setattr(vpn, "_run", fake_run)
    monkeypatch.setattr(vpn, "_sync_chap_secrets", fake_chap)
    monkeypatch.setattr(vpn, "log_activity", fake_log)
    user = type("U", (), {"id": 1, "role": "superadmin"})()
    with pytest.raises(DriverError):
        await vpn.create_tunnel(
            _CreateDb(),
            {"username": "mikrotik-9", "password": "rahasia1",
             "routes": []}, user)
    # Sertifikat yang sudah ada sebelum percobaan bukan milik
    # percobaan gagal: tidak boleh ikut terhapus.
    assert (tmp_path / "mikrotik-9.crt").exists()
    assert (tmp_path / "mikrotik-9.key").exists()
