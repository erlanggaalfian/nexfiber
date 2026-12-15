"""Item 15 antrean test ONU (2026-12-12): authorize Bridging
management static sukses dengan templat benar, tetapi Detail
mgmt_ip_mode dhcp, mask/gateway kosong, dan wan_ip_address persis
IP management. Akar: tulis balik authorize sukses memaksa
mgmt_ip_mode dhcp dan mengosongkan trio tanpa peduli mode static
form, dan derive ACS menyajikan ExternalIPAddress koneksi tunggal
management sebagai WAN karena penjaga item 13 hanya berlaku saat
AddressingType terbaca DHCP, padahal pohon kasus ini addressing,
mask, gateway, DNS, VLAN semuanya kosong.

Fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
import contextlib
from types import SimpleNamespace

from app.drivers.types import DriverResult
from app.services import onu_action_service, onu_service, tr069_service

MGMT_IP = "10.111.192.250"
MASK = "255.255.255.0"
GATEWAY = "10.111.192.1"


def _v(value):
    return {"_value": value}


def _device_single_conn(**over):
    # Pohon kasus 18: satu WANIPConnection, external_ip IP
    # management static, addressing/mask/gateway/dns/vlan kosong,
    # ConnectionType tidak terbaca.
    conn = {
        "Name": _v("1_INTERNET_R_VID_68"),
        "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ExternalIPAddress": _v(MGMT_IP),
    }
    conn.update(over)
    return {
        "_id": "000AC2-HG6045F3-TEST00000395",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": _v("TEST00000395")},
            "ManagementServer": {
                "ConnectionRequestURL": _v(f"http://{MGMT_IP}:7547/"),
            },
            "WANDevice": {"1": {"WANConnectionDevice": {
                "1": {"WANIPConnection": {"1": conn}},
            }}},
        },
    }


def _onu(**kw):
    base = dict(
        onu_mode="bridging", wan_mode=None, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address=MGMT_IP, wan_vlan=68,
        ip_address=MGMT_IP, mgmt_ip_mode="static",
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        wan_dns_secondary=None, mgmt_subnet_mask=MASK,
        mgmt_gateway=GATEWAY)
    base.update(kw)
    return SimpleNamespace(**base)


def test_item15_derive_koneksi_tunggal_tanpa_addressing_bukan_wan():
    derived = tr069_service._derive_from_device(_device_single_conn())
    assert derived["ip_address"] == MGMT_IP
    assert derived["wan_ip_address"] is None
    assert derived["_wan_ip_proven_absent"] is True
    # Simpanan basi hasil derive lama ikut dikosongkan, trio
    # management static tidak disentuh.
    onu = _onu()
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_ip_address is None
    assert onu.ip_address == MGMT_IP
    assert onu.mgmt_ip_mode == "static"
    assert onu.mgmt_subnet_mask == MASK
    assert onu.mgmt_gateway == GATEWAY


def test_item15_apply_cache_lama_tanpa_wan_mode_tabrakan_dibersihkan():
    # Derived cache sebelum perbaikan: wan_mode tidak terbaca,
    # wan_ip persis IP management static tanpa bukti lease/trio.
    onu = _onu()
    changed = tr069_service.apply_derived_wan(onu, {
        "wan_mode": None, "wan_ip_address": MGMT_IP,
        "ip_address": MGMT_IP})
    assert changed is True
    assert onu.wan_ip_address is None
    assert onu.mgmt_ip_mode == "static"
    assert onu.mgmt_subnet_mask == MASK


def test_item15_wan_sah_bukti_trio_ip_sama_tetap_disimpan():
    # WAN statis terbukti trio yang IP-nya kebetulan sama tidak
    # disentuh penjaga (cermin item 13).
    derived = tr069_service._derive_from_device(_device_single_conn(
        ConnectionType=_v("IP_Routed"), AddressingType=_v("Static"),
        SubnetMask=_v(MASK), DefaultGateway=_v(GATEWAY),
        VLANID=_v(68)))
    assert derived["wan_mode"] == "static"
    assert derived["wan_ip_address"] == MGMT_IP


def test_item15_wan_ip_beda_tanpa_addressing_tetap_disimpan():
    # Pohon sebagian dengan IP berbeda dari management bukan
    # bukti ketiadaan WAN.
    derived = tr069_service._derive_from_device(_device_single_conn(
        ExternalIPAddress=_v("172.29.68.10")))
    assert derived["wan_ip_address"] == "172.29.68.10"
    assert not derived.get("_wan_ip_proven_absent")


# --- tulis balik authorize Bridging management static -------------

class _WorkerDb:
    def __init__(self):
        self.user = SimpleNamespace(id=1, role="admin")
        self.no_autoflush = contextlib.nullcontext()

    async def get(self, model, pk):
        if model.__name__ == "User":
            return self.user
        return SimpleNamespace(id=pk, max_onu_per_port=128)

    async def scalar(self, stmt):
        return SimpleNamespace(
            id=1, is_active=True, acs_url="http://acs.example:7547/",
            username="acs", password_enc=None, mgmt_priority=2)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass

    def add(self, _obj):
        pass

    async def execute(self, stmt):
        if "users" in str(stmt):
            # Aktor lima kolom load_actor (putaran 593).
            row = (self.user.id, self.user.role, None, None, True)
            return SimpleNamespace(first=lambda: row)
        return SimpleNamespace(first=lambda: (9, 128))

    async def begin_nested(self):
        return SimpleNamespace(rollback=self._noop)

    async def _noop(self):
        pass


class _Driver:
    def __init__(self):
        self.authorize_calls = []

    async def authorize(self, req):
        self.authorize_calls.append(req)
        return DriverResult(success=True, raw_command="onu 106 ...",
                            raw_output="", message="ok")


def _worker_onu(**kw):
    base = dict(
        id=7375, olt_id=31, pon_port_id=9, onu_index=106,
        serial_number="TEST00000395", auth_type="sn",
        onu_type="ALL-ONT", name="test", description="test",
        loid=None, vlan_id=70,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None,
        config_state="configuring", wan_mode=None,
        onu_mode="bridging", wan_vlan=None, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address=None,
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        wan_remote_access=False, mgmt_ip_mode="static",
        mgmt_subnet_mask=MASK, mgmt_gateway=GATEWAY,
        ip_address=None,
        tr069_profile_id=None, config_method="omci",
        registered_at=None, registered_by=None,
        device_name=None, device_description=None,
        service_vlan_ids=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _patch_worker(monkeypatch, onu):
    pon = SimpleNamespace(id=9, slot=2, port=6, max_onus=128)
    vlan = SimpleNamespace(id=70, vlan_id=68, is_active=True,
                           olt_id=31, type="internet")

    async def fake_load(db, job):
        return onu, pon

    async def fake_false(*args, **kwargs):
        return False

    async def fake_none(*args, **kwargs):
        return None

    async def fake_lock_vlan(db, vlan_id):
        return vlan

    async def fake_lock_profiles(db, ids):
        return {}

    async def fake_mgmt_numbers(db, olt_id):
        return {100}

    async def fake_mgmt_profile(db, olt_id):
        return "VOIPMNG-10M"

    async def fake_claim_owned(db, job_id, started_at):
        return True

    async def fake_enqueue(db, onu_id, job_type, user, payload):
        return 235601

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "exists_index", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "lock_vlan_share",
                        fake_lock_vlan)
    monkeypatch.setattr(onu_service.onu_repo, "lock_speed_profiles_share",
                        fake_lock_profiles)
    monkeypatch.setattr(onu_service.onu_repo, "management_vlan_numbers",
                        fake_mgmt_numbers)
    monkeypatch.setattr(onu_service, "_reject_effective_management_vlan",
                        fake_none)
    monkeypatch.setattr(onu_service, "require_vlan_egress", fake_none)
    monkeypatch.setattr(onu_action_service, "_mgmt_tcont_profile_name",
                        fake_mgmt_profile)
    monkeypatch.setattr(onu_service.job_repo, "claim_owned",
                        fake_claim_owned)
    monkeypatch.setattr(onu_service, "enqueue_onu_job_by_id", fake_enqueue)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)


async def test_item15_authorize_bridging_static_trio_bertahan(monkeypatch):
    onu = _worker_onu()
    _patch_worker(monkeypatch, onu)
    driver = _Driver()
    job = SimpleNamespace(
        id=235600, job_type="authorize_onu",
        payload={"mgmt_ip": MGMT_IP, "tr069_enabled": True},
        created_by=1, started_at=None)
    await onu_service.authorize_onu(_WorkerDb(), job, driver)
    req = driver.authorize_calls[0]
    assert req.mgmt_mode == "static"
    assert req.mgmt_ip == MGMT_IP
    assert req.mgmt_subnet_mask == MASK
    assert req.mgmt_gateway == GATEWAY
    assert onu.config_state == "success"
    # Mode/trio form yang terbukti terkirim templat tidak
    # ditimpa dhcp kosong oleh tulis balik.
    assert onu.mgmt_ip_mode == "static"
    assert onu.mgmt_subnet_mask == MASK
    assert onu.mgmt_gateway == GATEWAY
    assert onu.ip_address == MGMT_IP
    # Cakupan item 13: mgmt_vlan/service_vlans dari templat.
    assert onu.service_vlan_ids == [68, 100]
    assert onu.wan_ip_address is None


async def test_item15_authorize_dhcp_tetap_dhcp_trio_bersih(monkeypatch):
    # Jalur DHCP tidak berubah: trio static lama dibersihkan.
    onu = _worker_onu(mgmt_ip_mode="dhcp", onu_mode="routing",
                      wan_mode="dhcp")
    _patch_worker(monkeypatch, onu)
    job = SimpleNamespace(
        id=235602, job_type="authorize_onu",
        payload={"mgmt_ip": None, "tr069_enabled": True},
        created_by=1, started_at=None)
    await onu_service.authorize_onu(_WorkerDb(), job, _Driver())
    assert onu.mgmt_ip_mode == "dhcp"
    assert onu.mgmt_subnet_mask is None
    assert onu.mgmt_gateway is None
    assert onu.service_vlan_ids == [68, 100]
