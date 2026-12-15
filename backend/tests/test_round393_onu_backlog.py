"""Item 13 antrean test ONU (2026-12-12): authorize Routing WAN
DHCP VLAN 68 + management DHCP sukses, tetapi ACS hanya membawa
satu WANIPConnection IP_Routed DHCP VLAN 68 yang ExternalIPAddress-
nya persis IP management, tanpa subnet mask/gateway/DNS. Derive
menyajikan IP management itu sebagai wan_ip_address padahal tidak
ada bukti lease DHCP VLAN 68. Selain itu mgmt_vlan/service_vlans
kosong sesudah sinkron karena tulis balik authorize tidak pernah
mengisi service_vlan_ids dari templat yang terbukti terkirim
(service-port 1 VLAN internet + service-port 2 VLAN management);
kolom itu hanya menunggu cermin provisioning SNMP 15 menit yang
bisa terlewat/parsial.

Semua fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
import contextlib
from types import SimpleNamespace

from app.drivers.types import DriverResult
from app.services import onu_action_service, onu_service, tr069_service

MGMT_IP = "10.111.192.148"


def _v(value):
    return {"_value": value}


def _device(*, external_ip=MGMT_IP, addressing="DHCP", mask=None,
            gateway=None, dns=None):
    conn = {
        "Name": _v("1_INTERNET_R_VID_68"),
        "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v("IP_Routed"),
        "AddressingType": _v(addressing),
        "ExternalIPAddress": _v(external_ip),
        "VLANID": _v(68),
    }
    if mask is not None:
        conn["SubnetMask"] = _v(mask)
    if gateway is not None:
        conn["DefaultGateway"] = _v(gateway)
    if dns is not None:
        conn["DNSServers"] = _v(dns)
    return {
        "_id": "000AC2-HG6045F3-TEST00000393",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": _v("TEST00000393")},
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
        onu_mode="routing", wan_mode="dhcp", pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address=MGMT_IP, wan_vlan=68,
        ip_address=MGMT_IP, mgmt_ip_mode="dhcp",
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        wan_dns_secondary=None, mgmt_subnet_mask=None,
        mgmt_gateway=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_item13_dhcp_tanpa_bukti_lease_ip_sama_management_kosong():
    derived = tr069_service._derive_from_device(_device())
    assert derived["wan_mode"] == "dhcp"
    assert derived["wan_vlan"] == 68
    # IP management tetap terbaca sebagai ip_address, bukan WAN.
    assert derived["ip_address"] == MGMT_IP
    assert derived["wan_ip_address"] is None
    assert derived["_wan_ip_proven_absent"] is True
    # Simpanan basi hasil derive lama ikut dikosongkan.
    onu = _onu()
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_ip_address is None
    assert onu.ip_address == MGMT_IP
    assert onu.mgmt_ip_mode == "dhcp"


def test_item13_dhcp_lease_terbukti_ip_sama_tetap_disimpan():
    # Mask/gateway/DNS lease terbaca: IP yang kebetulan sama dengan
    # management adalah lease WAN yang terbukti, bukan sisa basi.
    derived = tr069_service._derive_from_device(_device(
        mask="255.255.255.0", gateway="10.111.192.1",
        dns="10.111.192.1"))
    assert derived["wan_ip_address"] == MGMT_IP
    assert derived.get("_wan_lease_proven") is True
    onu = _onu(wan_ip_address=None)
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == MGMT_IP


def test_item13_dhcp_ip_beda_tanpa_mask_gateway_tetap_disimpan():
    # Pohon sebagian (mask/gateway belum ter-refresh) dengan IP
    # berbeda dari management bukan bukti ketiadaan lease.
    derived = tr069_service._derive_from_device(
        _device(external_ip="172.29.68.10"))
    assert derived["wan_ip_address"] == "172.29.68.10"
    assert not derived.get("_wan_ip_proven_absent")


def test_item13_statis_ip_sama_management_tetap_disimpan():
    derived = tr069_service._derive_from_device(_device(
        addressing="Static", mask="255.255.255.0",
        gateway="10.111.192.1"))
    assert derived["wan_mode"] == "static"
    assert derived["wan_ip_address"] == MGMT_IP


def test_item13_apply_derived_cache_lama_tabrakan_dibersihkan():
    # Derived dari cache sebelum perbaikan (tanpa penanda lease):
    # titik simpan tetap menolak IP management sebagai WAN DHCP.
    onu = _onu()
    changed = tr069_service.apply_derived_wan(onu, {
        "wan_mode": "dhcp", "wan_ip_address": MGMT_IP,
        "ip_address": MGMT_IP})
    assert changed is True
    assert onu.wan_ip_address is None
    assert onu.ip_address == MGMT_IP


# --- tulis balik authorize mengisi service_vlan_ids templat --------------

class _WorkerDb:
    def __init__(self):
        self.user = SimpleNamespace(id=1, role="admin")
        self.no_autoflush = contextlib.nullcontext()

    async def get(self, model, pk):
        if model.__name__ == "User":
            return self.user
        return SimpleNamespace(id=pk, max_onu_per_port=128)

    async def scalar(self, stmt):
        # Profil TR-069 default templat authorize.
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
        id=7373, olt_id=31, pon_port_id=9, onu_index=106,
        serial_number="TEST00000393", auth_type="sn",
        onu_type="ALL-ONT", name="test", description="test",
        loid=None, vlan_id=70,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None,
        config_state="configuring", wan_mode="dhcp",
        onu_mode="routing", wan_vlan=68, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address=None,
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        wan_remote_access=False, mgmt_ip_mode="dhcp",
        mgmt_subnet_mask=None, mgmt_gateway=None,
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
        return 235278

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


def _job():
    return SimpleNamespace(
        id=235255, job_type="authorize_onu",
        payload={"mgmt_ip": None, "tr069_enabled": True},
        created_by=1, started_at=None)


async def test_item13_authorize_sukses_isi_service_vlans_templat(monkeypatch):
    onu = _worker_onu()
    _patch_worker(monkeypatch, onu)
    driver = _Driver()
    await onu_service.authorize_onu(_WorkerDb(), _job(), driver)
    assert len(driver.authorize_calls) == 1
    assert driver.authorize_calls[0].vlan_id == 68
    assert driver.authorize_calls[0].mgmt_vlan == 100
    assert onu.config_state == "success"
    # mgmt_vlan Detail diturunkan dari daftar ini (is_management).
    assert onu.service_vlan_ids == [68, 100]


async def test_item13_resync_pertahankan_vlan_tambahan(monkeypatch):
    # VLAN attached tambahan di luar templat tidak dibuang tulis
    # balik resync; cermin provisioning berikutnya yang menilai.
    onu = _worker_onu(config_state="success", service_vlan_ids=[300])
    _patch_worker(monkeypatch, onu)
    job = _job()
    job.job_type = "resync_onu"
    await onu_service.authorize_onu(_WorkerDb(), job, _Driver())
    assert onu.service_vlan_ids == [68, 100, 300]
