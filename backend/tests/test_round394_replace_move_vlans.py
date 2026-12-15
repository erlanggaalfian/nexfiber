"""Putaran 394: replace/move sukses tidak boleh mengosongkan
service_vlan_ids dan mgmt_ip_mode yang baru dipasang templat
authorize internalnya.

Entry lama dihapus lalu authorize internal memasang templat penuh
(service-port 1 VLAN internet 68, service-port 2 VLAN management
100, ip-host 2 DHCP). Blok pembersihan konfigurasi lama sesudahnya
dulu menimpa service_vlan_ids dan mgmt_ip_mode menjadi None, jadi
Detail tampil tanpa service_vlans/mgmt_vlan sampai cermin
provisioning SNMP berikutnya, dan mode management inactive hilang
sehingga authorize berikutnya menghidupkan lagi manajemen yang
dimatikan operator. VLAN attached lama di luar templat (300) ikut
terhapus bersama entry lama dan tidak boleh dipertahankan.

Semua fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
import contextlib
from types import SimpleNamespace

from app.core.security import encrypt_secret
from app.drivers.types import DriverResult
from app.services import onu_action_service, onu_service


class _Result:
    def first(self):
        return (9, 128)

    def scalars(self):
        return self

    def all(self):
        return []


class _Db:
    def __init__(self, target_pon=None):
        self.user = SimpleNamespace(id=1, role="admin")
        self.target_pon = target_pon
        self.no_autoflush = contextlib.nullcontext()

    async def get(self, model, pk, **kwargs):
        if model.__name__ == "User":
            return self.user
        if model.__name__ == "PonPort" and self.target_pon is not None:
            return self.target_pon
        return SimpleNamespace(id=pk, max_onu_per_port=128)

    async def scalar(self, stmt):
        # Profil TR-069 default templat authorize; kunci PON tujuan
        # move dan OLT segar membaca atribut kapasitas yang sama.
        pon = self.target_pon
        return SimpleNamespace(
            id=pon.id if pon else 1, is_active=True,
            acs_url="http://acs.example:7547/",
            username="acs", password_enc=None, mgmt_priority=2,
            max_onus=128, max_onu_per_port=128,
            slot=pon.slot if pon else 2, port=pon.port if pon else 6,
            olt_id=31, oper_state="up")

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass

    def add(self, _obj):
        pass

    async def execute(self, stmt):
        if "pon_ports" in str(stmt):
            # Bacaan kolom target move (putaran 595).
            pon = self.target_pon
            return SimpleNamespace(first=lambda: pon)
        if "users" in str(stmt):
            # Aktor lima kolom load_actor (putaran 593).
            row = (self.user.id, self.user.role, None, None, True)
            return SimpleNamespace(first=lambda: row)
        return _Result()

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

    async def list_onu_ids(self, slot, port):
        return {1, 2}


def _onu(**kw):
    base = dict(
        id=7373, olt_id=31, pon_port_id=9, onu_index=106,
        serial_number="TEST00000393", auth_type="sn",
        onu_type="ALL-ONT", name="test", description="test",
        loid=None, vlan_id=70,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None,
        config_state="success", wan_mode="pppoe",
        onu_mode="routing", wan_vlan=68, pppoe_username="pelanggan",
        pppoe_password_enc=encrypt_secret("rahasia-test"), wan_ip_address="172.29.68.10",
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        wan_dns_secondary=None, wan_remote_access=False,
        mgmt_ip_mode="dhcp", ip_address="10.111.192.148",
        mgmt_subnet_mask=None, mgmt_gateway=None,
        tr069_profile_id=None, config_method="omci",
        genieacs_device_id=None, mac_address=None,
        software_version=None, hardware_version=None,
        port_configs={"eth": {}}, service_port_indices=[1, 2, 3],
        registered_at=None, registered_by=None,
        device_name=None, device_description=None,
        service_vlan_ids=[68, 100, 300])
    base.update(kw)
    return SimpleNamespace(**base)


def _patch(monkeypatch, onu, pon=None):
    pon = pon or SimpleNamespace(id=9, slot=2, port=6, max_onus=128,
                                 olt_id=31, oper_state="up")
    vlan = SimpleNamespace(id=70, vlan_id=68, is_active=True,
                           olt_id=31, type="internet")

    async def fake_load(db, job):
        # _load asli membaca PON dari pon_port_id baris saat ini:
        # sesudah move mengubahnya, authorize internal membaca
        # PON tujuan.
        if getattr(db, "target_pon", None) is not None \
                and onu.pon_port_id == db.target_pon.id:
            return onu, db.target_pon
        return onu, pon

    async def fake_false(*args, **kwargs):
        return False

    async def fake_none(*args, **kwargs):
        return None

    async def fake_true(*args, **kwargs):
        return True

    async def fake_delete(*args, **kwargs):
        return DriverResult(success=True, raw_command="no onu",
                            raw_output="", message="ok")

    async def fake_lock_vlan(db, vlan_id):
        return vlan

    async def fake_lock_profiles(db, ids):
        return {}

    async def fake_mgmt_numbers(db, olt_id):
        return {100}

    async def fake_mgmt_profile(db, olt_id):
        return "VOIPMNG-10M"

    async def fake_enqueue(db, onu_id, job_type, user, payload):
        return 235278

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    async def fake_prereqs(*args, **kwargs):
        return set()

    monkeypatch.setattr(onu_service, "_validate_reauthorize_prereqs",
                        fake_prereqs)
    monkeypatch.setattr(onu_service, "_delete_for_reauthorize",
                        fake_delete)
    monkeypatch.setattr(onu_service, "_record", fake_none)
    monkeypatch.setattr(onu_service, "_require_claim_owned", fake_none)
    monkeypatch.setattr(onu_service, "log_activity", fake_none)
    monkeypatch.setattr(onu_service, "splitter_pon_conflict", fake_none)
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
    monkeypatch.setattr(onu_service.job_repo, "claim_owned", fake_true)
    monkeypatch.setattr(onu_service, "enqueue_onu_job_by_id", fake_enqueue)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    return pon


def _job(job_type, payload):
    return SimpleNamespace(id=235255, job_type=job_type, payload=payload,
                           created_by=1, started_at=None)


async def test_replace_sukses_pertahankan_vlan_templat(monkeypatch):
    onu = _onu()
    _patch(monkeypatch, onu)
    driver = _Driver()
    await onu_service.replace_onu(
        _Db(), _job("replace_onu", {"serial_number": "TEST00000394"}),
        driver)
    assert driver.authorize_calls[0].vlan_id == 68
    assert driver.authorize_calls[0].mgmt_vlan == 100
    # Templat yang terbukti terkirim, tanpa VLAN attached lama 300
    # yang ikut terhapus bersama entry lama.
    assert onu.service_vlan_ids == [68, 100]
    assert onu.mgmt_ip_mode == "dhcp"
    # Konfigurasi perangkat lama tetap dikosongkan jujur, niat
    # WAN dipertahankan untuk rantai pemulihan (item 26).
    assert onu.ip_address is None
    assert onu.wan_mode == "pppoe" and onu.pppoe_username == "pelanggan"
    assert onu.service_port_indices is None


async def test_move_sukses_pertahankan_vlan_templat(monkeypatch):
    onu = _onu()
    target = SimpleNamespace(id=10, slot=2, port=7, max_onus=128,
                             olt_id=31, oper_state="up")
    _patch(monkeypatch, onu)
    driver = _Driver()
    await onu_service.move_onu(
        _Db(target_pon=target),
        _job("move_onu", {"pon_port_id": 10}), driver)
    assert onu.pon_port_id == 10
    assert driver.authorize_calls[0].mgmt_vlan == 100
    assert onu.service_vlan_ids == [68, 100]
    assert onu.mgmt_ip_mode == "dhcp"
    assert onu.ip_address is None
    assert onu.wan_mode == "pppoe" and onu.pppoe_username == "pelanggan"


async def test_replace_mgmt_inactive_tidak_hidup_lagi(monkeypatch):
    onu = _onu(mgmt_ip_mode="inactive", ip_address=None,
               service_vlan_ids=[68, 300])
    _patch(monkeypatch, onu)
    driver = _Driver()
    await onu_service.replace_onu(
        _Db(), _job("replace_onu", {"serial_number": "TEST00000394"}),
        driver)
    # Templat tanpa manajemen: hanya VLAN internet, dan pilihan
    # inactive operator bertahan (bukan None yang di authorize
    # berikutnya dibaca sebagai dhcp).
    assert driver.authorize_calls[0].mgmt_vlan is None
    assert onu.service_vlan_ids == [68]
    assert onu.mgmt_ip_mode == "inactive"


async def test_replace_tanpa_vlan_internet_daftar_kosong_jujur(monkeypatch):
    onu = _onu(vlan_id=None, wan_mode=None, wan_vlan=None,
               service_vlan_ids=[200])
    _patch(monkeypatch, onu)
    await onu_service.replace_onu(
        _Db(), _job("replace_onu", {"serial_number": "TEST00000394"}),
        _Driver())
    # Entry baru tanpa service-port apa pun: kosong terbukti,
    # bukan daftar lama dan bukan tidak diketahui.
    assert onu.service_vlan_ids == []
