"""Putaran 292 backend A/B.

A292-1: Mode ONU dengan config_method eksplisit "tr069" pada ONU
yang config_method-nya bukan tr069 sebelumnya jatuh diam-diam ke
jalur OMCI: _resolve_config_method memvalidasi nilai, tetapi
cabang TR-069 run_action mensyaratkan ONU tr069 juga, sehingga
pilihan metode eksplisit operator diganti CLI OLT tanpa galat.
Metode hanya memilih cara kirim WAN (DECISIONS 2026-12-04), dan
kirim lewat ACS mustahil untuk ONU yang belum terdaftar TR-069:
pilihan eksplisit itu harus dijawab 422, bukan diganti diam-diam.
Arah sebaliknya (omci eksplisit pada ONU tr069) tetap sah.

A292-2: field port pada aksi voip-enable/voip-disable diterima
tanpa validasi apa pun: port bukan int, bool, atau di luar
rentang port POTS (voip_ports katalog maks 32) sukses diam-diam
padahal builder tidak pernah membacanya. Nilai sampah pada
field sah adalah kesalahan bentuk permintaan (422), pola
_opt_int_field field opsional lain.

A292-3: set-params TR-069 bentuk silang fields/items diterima,
separuhnya dibuang worker diam-diam sementara job sukses.
A292-4: index/wlan_index/base_path tak relevan per section
set-params diterima lalu diabaikan (base tetap worker).
A292-5: port forward field lintas-action add/delete diterima
lalu diabaikan (add membuang path, delete hanya membaca path).
A292-6: security FiberHome field master/aturan tercampur antar
action diterima lalu diabaikan (add ber-remote_access=false
tidak mematikan akses web WAN).
A292-7: uji koneksi OLT model tanpa vendor diabaikan diam-diam,
asimetris dengan vendor tanpa model yang ditolak 422.
A292-8: PonPortUpdate satu-satunya skema PATCH tanpa gerbang
null PatchModel; null eksplisit field device dijawab 200 tanpa
perubahan, bukan 422 seperti PATCH lain.

B292-1: update/delete/sync tunnel VPN membaca routes dari
potret sesi tanpa kunci baris: update password-saja yang
memuat tunnel sebelum update routes bersamaan commit memasang
lagi route yang baru dicabut dan menimpa CCD dengan routes
lama; route kernel yatimnya tidak pernah dicabut karena
_apply_routes hanya memasang. Perbaikan: kunci baris FOR
UPDATE di ketiga jalur plus sapuan route yatim di sync.

B292-2: transfer OLT terblokir 409 permanen bila splitter
bersama berada di ember coded/nz (atau manual berzone yang
sudah milik pemilik baru): identitas clone sama persis dengan
sumber dan sumber dikecualikan dari peta pakai-ulang, jadi
insert clone selalu menabrak indeks uniknya sendiri. Sumber
adalah target pakai-ulang yang benar karena identitasnya
berjangkar OLT/zone, bukan pemilik.

B292-3: bucket batas ekor rollup seri armada terhitung ganda
pada bucket di atas 30 menit: potong rollup sebelum hi dan
potong mentah sesudah hi mendarat di (bucket, ONU) yang sama
tanpa pengelompokan ulang, sehingga rata-rata per ONU menjadi
rata-rata dua rata-rata parsial berbobot sama dan measured
menghitung ONU dua kali.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.services import onu_action_service as oas


def _onu_pon(config_method="omci"):
    onu = SimpleNamespace(
        id=7, olt_id=1, pon_port_id=3, onu_index=5,
        serial_number="ZTEG12345678", config_state="success",
        config_method=config_method, external_id="EXT-1")
    pon = SimpleNamespace(id=3, slot=1, port=2)
    return onu, pon


# --- A292-1: config_method tr069 eksplisit pada ONU OMCI --------------------

def test_config_method_tr069_eksplisit_pada_onu_omci_ditolak():
    onu, _pon = _onu_pon("omci")
    with pytest.raises(ValidationAppError, match="not registered for TR-069"):
        oas._resolve_config_method({"config_method": "tr069"}, onu)


def test_config_method_tr069_eksplisit_pada_onu_tr069_sah():
    onu, _pon = _onu_pon("tr069")
    assert oas._resolve_config_method(
        {"config_method": "tr069"}, onu) == "tr069"


def test_config_method_omci_eksplisit_pada_onu_tr069_sah():
    # DECISIONS 2026-12-04: memilih OMCI pada ONU TR-069 sah,
    # profil TR-069 tetap terpasang, WAN saja yang lewat CLI.
    onu, _pon = _onu_pon("tr069")
    assert oas._resolve_config_method(
        {"config_method": "omci"}, onu) == "omci"


def test_config_method_absen_memakai_metode_onu():
    onu, _pon = _onu_pon("omci")
    assert oas._resolve_config_method({}, onu) == "omci"
    onu, _pon = _onu_pon("tr069")
    assert oas._resolve_config_method(
        {"config_method": None}, onu) == "tr069"


# --- A292-2: port VoIP wajib int dalam rentang bila disebut -----------------

@pytest.mark.parametrize("port", ["1", True, 0, 33, 99999, [1]])
def test_voip_port_tidak_sah_ditolak(port):
    onu, pon = _onu_pon()
    with pytest.raises(ValidationAppError, match="port must be a number"):
        oas._build_commands("voip-enable", onu, pon, {"port": port})


def test_voip_port_sah_tetap_membangun():
    onu, pon = _onu_pon()
    commands = oas._build_commands("voip-enable", onu, pon, {"port": 1})
    assert commands == ["pon-onu-mng gpon-onu_1/1/2:5",
                        "voip protocol sip", "exit"]


def test_voip_tanpa_port_tetap_membangun():
    onu, pon = _onu_pon()
    commands = oas._build_commands("voip-disable", onu, pon, {})
    assert commands == ["pon-onu-mng gpon-onu_1/1/2:5",
                        "voip protocol none", "exit"]


# --- A292-3: bentuk silang fields/items set-params --------------------------

_PPP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
             ".WANPPPConnection.1")
_GENERIC_ITEM = {"path": "InternetGatewayDevice.DeviceInfo.SoftwareVersion",
                 "value": "x", "type": "xsd:string"}


def _validate(payload):
    from app.services import tr069_service

    return tr069_service._validate_set_params(payload)


def test_set_params_section_dengan_items_ditolak():
    with pytest.raises(ValidationAppError, match="items is not used"):
        _validate({"section": "ppp", "base_path": _PPP_BASE,
                   "fields": {"enable": True}, "items": [_GENERIC_ITEM]})


def test_set_params_generic_dengan_fields_ditolak():
    with pytest.raises(ValidationAppError, match="fields is not used"):
        _validate({"section": "generic", "items": [_GENERIC_ITEM],
                   "fields": {"enable": True}})


def test_set_params_bentuk_bersih_tetap_sah():
    _validate({"section": "ppp", "base_path": _PPP_BASE,
               "fields": {"enable": True}, "items": []})
    _validate({"section": "generic", "items": [_GENERIC_ITEM],
               "fields": {}})
    # fields serba-null tidak punya field efektif (semantik
    # present_fields worker), jadi bukan bentuk silang.
    _validate({"section": "generic", "items": [_GENERIC_ITEM],
               "fields": {"enable": None}})


# --- A292-4: index/wlan_index/base_path tak relevan per section -------------

def test_set_params_base_path_tak_relevan_ditolak():
    with pytest.raises(ValidationAppError, match="base_path is not used"):
        _validate({"section": "security",
                   "base_path": "InternetGatewayDevice.ManagementServer",
                   "fields": {"acl_enable": True}})
    with pytest.raises(ValidationAppError, match="base_path is not used"):
        _validate({"section": "generic", "base_path": _PPP_BASE,
                   "items": [_GENERIC_ITEM]})


async def test_router_set_params_index_tak_relevan_ditolak():
    from app.routers import tr069 as tr069_router
    from app.schemas.tr069 import Tr069ActionBody

    body = Tr069ActionBody(section="security", index=5,
                           fields={"acl_enable": True})
    with pytest.raises(ValidationAppError, match="index is not used"):
        await tr069_router.onu_tr069_action(7, "set-params", body, None, None)


async def test_router_set_params_wlan_index_tak_relevan_ditolak():
    from app.routers import tr069 as tr069_router
    from app.schemas.tr069 import Tr069ActionBody

    body = Tr069ActionBody(section="wlan", index=5, wlan_index=2,
                           fields={"ssid": "Rumah"})
    with pytest.raises(ValidationAppError, match="index is not used"):
        await tr069_router.onu_tr069_action(7, "set-params", body, None, None)
    body = Tr069ActionBody(section="security", wlan_index=2,
                           fields={"acl_enable": True})
    with pytest.raises(ValidationAppError, match="wlan_index is not used"):
        await tr069_router.onu_tr069_action(7, "set-params", body, None, None)


async def test_router_set_params_index_relevan_lolos(monkeypatch):
    from app.routers import tr069 as tr069_router
    from app.schemas.tr069 import Tr069ActionBody

    async def _fake_enqueue(_db, _onu_id, _kind, _payload, _user):
        return 4242

    monkeypatch.setattr(tr069_router.svc, "enqueue_action", _fake_enqueue)
    body = Tr069ActionBody(section="lan_port", index=2,
                           fields={"enable": True})
    accepted = await tr069_router.onu_tr069_action(
        7, "set-params", body, None, None)
    assert accepted.job_id == 4242
    body = Tr069ActionBody(section="wlan", wlan_index=3,
                           fields={"ssid": "Rumah"})
    accepted = await tr069_router.onu_tr069_action(
        7, "set-params", body, None, None)
    assert accepted.job_id == 4242


# --- A292-5: port forward field lintas-action -------------------------------

_PF_PATH = _PPP_BASE + ".PortMapping.9"
_PF_ADD_FIELDS = {"action": "add", "external_port": 8080,
                  "internal_port": 80, "internal_client": "192.0.2.5"}


def test_port_forward_add_dengan_path_ditolak():
    with pytest.raises(ValidationAppError, match="path is not used"):
        _validate({"section": "port_forward", "base_path": _PPP_BASE,
                   "fields": {**_PF_ADD_FIELDS, "path": _PF_PATH}})


@pytest.mark.parametrize("foreign", [
    {"external_port": 9999}, {"internal_client": "192.0.2.9"},
    {"wan_path": _PPP_BASE}, {"description": "lain"},
])
def test_port_forward_delete_dengan_field_add_ditolak(foreign):
    with pytest.raises(ValidationAppError, match="not used by port forward delete"):
        _validate({"section": "port_forward",
                   "fields": {"action": "delete", "path": _PF_PATH,
                              **foreign}})


def test_port_forward_delete_dengan_base_path_ditolak():
    with pytest.raises(ValidationAppError,
                       match="base_path is not used by port forward delete"):
        _validate({"section": "port_forward", "base_path": _PPP_BASE,
                   "fields": {"action": "delete", "path": _PF_PATH}})


def test_port_forward_bersih_tetap_sah():
    _validate({"section": "port_forward", "base_path": _PPP_BASE,
               "fields": dict(_PF_ADD_FIELDS)})
    _validate({"section": "port_forward",
               "fields": {"action": "delete", "path": _PF_PATH}})


# --- A292-6: security FiberHome field lintas-action -------------------------

@pytest.mark.parametrize("fields", [
    {"action": "set_master", "acl_enable": True, "start_ip": "192.0.2.1"},
    {"action": "set_master", "acl_enable": True, "index": 3},
    {"action": "add", "start_ip": "192.0.2.1", "remote_access": False},
    {"action": "add", "start_ip": "192.0.2.1", "index": 7},
    {"action": "update", "index": 2, "enable": True, "acl_enable": False},
    {"action": "delete", "index": 2, "acl_enable": False},
    {"action": "delete", "index": 2, "start_ip": "192.0.2.1"},
])
def test_security_fh_field_lintas_action_ditolak(fields):
    with pytest.raises(ValidationAppError,
                       match="not used by FiberHome ACL action"):
        _validate({"section": "security_fh", "fields": fields})


@pytest.mark.parametrize("fields", [
    {"action": "set_master", "acl_enable": True, "remote_access": False},
    {"action": "add", "start_ip": "192.0.2.1", "enable": True},
    {"action": "update", "index": 2, "enable": False},
    {"action": "delete", "index": 2},
])
def test_security_fh_bersih_tetap_sah(fields):
    _validate({"section": "security_fh", "fields": fields})


# --- A292-7: uji koneksi model tanpa vendor ---------------------------------

class _FakeSnmp292:
    def __init__(self, *_args, **_kwargs):
        pass

    async def bulkwalk(self, oid):
        return [(oid, "ZTE ZXAN C320 V2.1.0")]


def _test_body292(**overrides):
    values = {"host": "192.0.2.10", "snmp_community": "public",
              "snmp_port": 161, "snmp_version": "2c"}
    values.update(overrides)
    return SimpleNamespace(**values)


async def test_uji_koneksi_model_tanpa_vendor_422(monkeypatch):
    from app.services import olt_service

    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmp292)
    user = SimpleNamespace(id=292, role="admin", admin_id=None)
    with pytest.raises(ValidationAppError, match="vendor is required"):
        await olt_service.test_connection(
            None, _test_body292(model="TIDAK-ADA-DRIVERNYA"), user)


async def test_uji_koneksi_pasangan_vendor_model_sah(monkeypatch):
    from app.services import olt_service

    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmp292)

    async def _noop_log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(olt_service, "log_activity", _noop_log)

    class _FakeDb292:
        async def commit(self):
            return None

    user = SimpleNamespace(id=292, role="admin", admin_id=None)
    result = await olt_service.test_connection(
        _FakeDb292(), _test_body292(vendor="zte", model="C320"), user)
    assert result.success is True


# --- A292-8: PonPortUpdate gerbang null PatchModel --------------------------

@pytest.mark.parametrize("field", ["admin_state", "range_m", "rogue_detect"])
def test_pon_port_update_null_eksplisit_ditolak(field):
    from pydantic import ValidationError as PydanticValidationError

    from app.schemas.olt import PonPortUpdate

    with pytest.raises(PydanticValidationError, match="must not be null"):
        PonPortUpdate(**{field: None})


def test_pon_port_update_max_onus_null_tetap_clearable():
    from app.schemas.olt import PonPortUpdate

    cleared = PonPortUpdate(max_onus=None)
    assert "max_onus" in cleared.model_fields_set
    assert PonPortUpdate(max_onus=64).max_onus == 64
    assert PonPortUpdate().max_onus is None


# --- B292-1: kunci baris tunnel VPN + sapuan route yatim --------------------

def test_orphan_kernel_routes_keputusan():
    import ipaddress

    from app.services import vpn_service

    subnet = ipaddress.IPv4Network("10.198.198.0/24")
    expected = {("192.0.2.0", "255.255.255.0", "10.198.198.6")}
    present = {
        ("192.0.2.0", "255.255.255.0", "10.198.198.6"),   # diharapkan
        ("198.51.100.0", "255.255.255.0", "10.198.198.6"),  # yatim
        ("203.0.113.0", "255.255.255.0", "10.198.198.9"),   # yatim, gw bebas
        ("0.0.0.0", "0.0.0.0", "10.198.198.6"),             # default: jangan sentuh
        ("192.0.2.0", "255.255.255.0", "192.168.1.1"),      # gw di luar subnet
        ("192.0.2.0", "255.255.255.0", "0.0.0.0"),          # tanpa gateway
        ("192.0.2.0", "255.0.255.0", "10.198.198.6"),       # mask tak kontigu
    }
    orphans = vpn_service._orphan_kernel_routes(present, expected, subnet)
    assert orphans == [("198.51.100.0/24", "10.198.198.6"),
                       ("203.0.113.0/24", "10.198.198.9")]


def test_expected_kernel_routes_hanya_terhubung():
    from app.services import vpn_service

    tunnels = [
        SimpleNamespace(status="connected", tunnel_ip="10.198.198.6",
                        routes=["192.0.2.0/24"]),
        SimpleNamespace(status="disconnected", tunnel_ip="10.198.198.7",
                        routes=["198.51.100.0/24"]),
        SimpleNamespace(status="connected", tunnel_ip=None,
                        routes=["203.0.113.0/24"]),
    ]
    assert vpn_service._expected_kernel_routes(tunnels) == {
        ("192.0.2.0", "255.255.255.0", "10.198.198.6")}


class _FakeVpnSession292:
    def __init__(self, tunnel):
        self.tunnel = tunnel
        self.events = []
        # Dialek Postgres supaya jalur kunci FOR UPDATE yang
        # dinilai, bukan fallback get polos sesi fake.
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

    async def scalar(self, stmt):
        from sqlalchemy.dialects import postgresql

        sql = str(stmt.compile(dialect=postgresql.dialect()))
        self.events.append(("scalar", sql))
        return self.tunnel

    async def get(self, _model, _ident, **kwargs):
        self.events.append(("get", kwargs))
        return self.tunnel

    async def flush(self):
        self.events.append(("flush", None))

    async def rollback(self):
        self.events.append(("rollback", None))

    async def commit(self):
        self.events.append(("commit", None))


async def test_update_tunnel_mengunci_baris_sebelum_flush(monkeypatch):
    from app.services import vpn_service

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(vpn_service, "_ccd_write", _noop)
    monkeypatch.setattr(vpn_service, "_sync_chap_secrets", _noop)
    monkeypatch.setattr(vpn_service, "log_activity", _noop)
    from datetime import UTC, datetime

    _now = datetime(2026, 12, 11, tzinfo=UTC)
    tunnel = SimpleNamespace(
        id=5, username="mikrotik-1", routes=["192.0.2.0/24"],
        password_enc="lama", status="disconnected", tunnel_ip=None,
        client_ip=None, last_seen_at=None, cert_issued_at=None,
        created_at=_now, updated_at=_now)
    db = _FakeVpnSession292(tunnel)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    await vpn_service.update_tunnel(
        db, 5, {"password": "rahasia-kuat-292"}, user)
    get_kwargs = [kw for name, kw in db.events if name == "get"]
    assert get_kwargs and get_kwargs[0].get("with_for_update") is True
    assert get_kwargs[0].get("populate_existing") is True
    names = [name for name, _kw in db.events]
    assert names.index("get") < names.index("flush")


async def test_sync_melewati_tunnel_yang_hilang_di_bawah_kunci(monkeypatch):
    from app.services import vpn_service

    tunnel = SimpleNamespace(
        id=5, username="mikrotik-1", routes=["192.0.2.0/24"],
        password_enc="x", status="connected", tunnel_ip="10.198.198.6",
        client_ip="203.0.113.1", last_seen_at=None)
    calls = []

    async def _record(name):
        async def _fn(*args, **kwargs):
            calls.append(name)
            return []
        return _fn

    async def _live():
        return {"mikrotik-1": {"client_ip": "203.0.113.1",
                               "tunnel_ip": "10.198.198.6"}}

    monkeypatch.setattr(vpn_service, "_read_live_status", _live)
    monkeypatch.setattr(vpn_service, "_apply_routes", await _record("apply"))
    monkeypatch.setattr(vpn_service, "_ccd_write", await _record("ccd"))
    monkeypatch.setattr(vpn_service, "_sync_chap_secrets",
                        await _record("chap"))
    monkeypatch.setattr(vpn_service, "_read_kernel_routes", lambda: set())

    async def _settings(_db):
        return {"subnet": "10.198.198.0/24"}

    monkeypatch.setattr(vpn_service, "get_settings", _settings)

    class _Result:
        def scalars(self):
            return SimpleNamespace(all=lambda: [tunnel])

    class _Db:
        bind = None

        async def execute(self, _stmt):
            return _Result()

        async def get(self, _model, _ident, **_kwargs):
            return None  # terhapus di antara enumerasi dan kunci

        async def commit(self):
            return None

    result = await vpn_service.sync_status(_Db())
    assert "ccd" not in calls and "apply" not in calls
    assert result["connected"] == 0


async def test_sync_memakai_routes_segar_dan_menyapu_yatim(monkeypatch):
    from app.services import vpn_service

    # Potret enumerasi basi (routes lama); baris terkunci segar
    # membawa routes hasil update bersamaan yang sudah commit.
    stale = SimpleNamespace(
        id=5, username="mikrotik-1", routes=["192.0.2.0/24"],
        password_enc="x", status="disconnected", tunnel_ip=None,
        client_ip=None, last_seen_at=None)
    fresh = SimpleNamespace(
        id=5, username="mikrotik-1", routes=["198.51.100.0/24"],
        password_enc="x", status="disconnected", tunnel_ip=None,
        client_ip=None, last_seen_at=None)
    run_calls = []
    ccd_calls = []

    async def _run(args):
        run_calls.append(args)
        return None

    async def _ccd(username, routes, **_kwargs):
        ccd_calls.append((username, list(routes)))

    async def _chap(_db, *_args):
        return []

    async def _live():
        return {"mikrotik-1": {"client_ip": "203.0.113.1",
                               "tunnel_ip": "10.198.198.6"}}

    async def _settings(_db):
        return {"subnet": "10.198.198.0/24"}

    monkeypatch.setattr(vpn_service, "_read_live_status", _live)
    monkeypatch.setattr(vpn_service, "_run", _run)
    monkeypatch.setattr(vpn_service, "_ccd_write", _ccd)
    monkeypatch.setattr(vpn_service, "_sync_chap_secrets", _chap)
    monkeypatch.setattr(vpn_service, "get_settings", _settings)
    monkeypatch.setattr(vpn_service, "_read_kernel_routes", lambda: {
        ("198.51.100.0", "255.255.255.0", "10.198.198.6"),
        ("192.0.2.0", "255.255.255.0", "10.198.198.6"),
        ("0.0.0.0", "0.0.0.0", "10.198.198.6"),
    })

    class _Result:
        def scalars(self):
            return SimpleNamespace(all=lambda: [stale])

    class _Db:
        bind = None

        async def execute(self, _stmt):
            return _Result()

        async def get(self, _model, _ident, **_kwargs):
            return fresh

        async def commit(self):
            return None

    result = await vpn_service.sync_status(_Db())
    assert result["connected"] == 1
    # CCD ditulis dari routes segar baris terkunci, bukan potret basi.
    assert ccd_calls == [("mikrotik-1", ["198.51.100.0/24"])]
    # Route segar yang sudah terpasang dilewati; route lama yatim
    # dicabut sapuan; route default tidak disentuh.
    assert run_calls == [[
        "sudo", vpn_service.HELPER, "route", "del",
        "192.0.2.0/24", "10.198.198.6"]]


# --- B292-2: splitter bersama seidentitas memakai ulang sumber --------------

class _FakeSplitterResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _FakeSplitterSession:
    def __init__(self, candidates, moving):
        self.candidates = candidates
        self.moving = moving
        self.added = []

    async def execute(self, stmt):
        sql = str(stmt)
        if "FROM onus" in sql:
            # moving_ports memilih (splitter_id, splitter_port);
            # cek muat hanya memilih splitter_port (splitter_id
            # hanya di WHERE-nya).
            if "splitter_id" in sql.split("FROM")[0]:
                return _FakeSplitterResult(self.moving)
            return _FakeSplitterResult([])
        return _FakeSplitterResult(self.candidates)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if obj.id is None:
                obj.id = 900 + self.added.index(obj)

    async def rollback(self):
        return None


def _splitter292(**overrides):
    from app.models.splitter import Splitter

    values = {"id": 11, "name": "ODP A", "code": None, "zone_id": None,
              "olt_id": None, "pon_port_id": None, "parent_id": None}
    values.update(overrides)
    return Splitter(**values)


@pytest.mark.parametrize("sp_kwargs,zone_remap,expected_zone", [
    # coded ber-olt_id OLT yang ditransfer
    ({"code": "ODP-01", "olt_id": 1}, {}, None),
    # nz global
    ({"code": None, "olt_id": None}, {}, None),
    # nz ber-olt_id OLT yang ditransfer
    ({"code": None, "olt_id": 1}, {}, None),
    # manual yang zonanya sudah milik pemilik baru (remap identitas)
    ({"code": None, "zone_id": 5}, {5: 5}, 5),
])
async def test_splitter_bersama_seidentitas_memakai_sumber(
        sp_kwargs, zone_remap, expected_zone):
    from app.services import olt_service

    sp = _splitter292(**sp_kwargs)
    db = _FakeSplitterSession([sp], [(sp.id, 3)])
    targets = await olt_service._clone_shared_splitters(
        db, {sp.id: sp}, {sp.id}, zone_remap, 1)
    assert db.added == []
    assert targets == {sp.id: (sp.id, expected_zone)}


async def test_splitter_manual_seidentitas_lain_tetap_menang():
    # Zone sudah milik pemilik baru dan splitter seidentitas
    # lain ada di sana: baris itu targetnya, bukan sumber
    # (semantik pakai-ulang putaran 115 dipertahankan).
    from app.services import olt_service

    sp = _splitter292(code=None, zone_id=5)
    existing = _splitter292(id=99, code=None, zone_id=5)
    db = _FakeSplitterSession([sp, existing], [(sp.id, 3)])
    targets = await olt_service._clone_shared_splitters(
        db, {sp.id: sp}, {sp.id}, {5: 5}, 1)
    assert db.added == []
    assert targets == {sp.id: (99, 5)}


async def test_splitter_manual_zone_teremap_tetap_diclone():
    from app.services import olt_service

    sp = _splitter292(code=None, zone_id=5)
    db = _FakeSplitterSession([sp], [(sp.id, 3)])
    targets = await olt_service._clone_shared_splitters(
        db, {sp.id: sp}, {sp.id}, {5: 9}, 1)
    assert len(db.added) == 1
    assert db.added[0].zone_id == 9
    assert targets == {sp.id: (db.added[0].id, 9)}


# --- B292-3: pengelompokan ulang gabungan ekor rollup -----------------------

def _group_by_count(stmt) -> int:
    from sqlalchemy.dialects import postgresql

    sql = str(stmt.compile(dialect=postgresql.dialect()))
    return sql.upper().count("GROUP BY")


class _FakeSeriesDb:
    def __init__(self):
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return []


def _series_fake(monkeypatch, gd):
    from datetime import UTC, datetime

    async def _noop(*_args, **_kwargs):
        return None

    hi = datetime(2026, 12, 11, 10, 30, tzinfo=UTC)

    async def _bounds(_db, _kind, _start, _end):
        return hi, hi

    monkeypatch.setattr(gd, "_set_series_work_mem", _noop)
    monkeypatch.setattr(gd, "_set_series_parallel", _noop)
    monkeypatch.setattr(gd, "_rollup_tail_bounds", _bounds)
    start = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
    end = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    return start, end


async def test_seri_rollup_ekor_bucket60_dikelompokkan_ulang(monkeypatch):
    from app.services import graph_data_service as gd

    start, end = _series_fake(monkeypatch, gd)
    db = _FakeSeriesDb()
    await gd._series_rows_rollup(db, "traffic", start, end, None, 60)
    # rollup inner + raw inner + merged + outer
    assert _group_by_count(db.stmt) == 4


async def test_seri_rollup_ekor_bucket30_tanpa_pengulangan(monkeypatch):
    from app.services import graph_data_service as gd

    start, end = _series_fake(monkeypatch, gd)
    db = _FakeSeriesDb()
    await gd._series_rows_rollup(db, "traffic", start, end, None, 30)
    # rollup inner + raw inner + outer (tepi hi saling lepas)
    assert _group_by_count(db.stmt) == 3


async def test_seri_hibrida_ekor_bucket60_dikelompokkan_ulang(monkeypatch):
    from app.services import graph_data_service as gd

    start, end = _series_fake(monkeypatch, gd)
    db = _FakeSeriesDb()
    await gd._series_rows_hybrid(db, "traffic", start, end, None, 60, [7])
    # rollup inner + raw tak tercakup + raw ekor + merged + outer
    assert _group_by_count(db.stmt) == 5
