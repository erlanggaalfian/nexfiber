"""Putaran 178 (rotasi A API + B lapisan data).

A178-1: server_host VPN menerima IPv4 not unicast (224.0.0.5,
0.0.0.0, 255.255.255.255, loopback) dan bentuk IPv4 rusak
(999.999.999.999 lolos regex hostname) lalu mengalir apa adanya ke
skrip .rsc MikroTik (connect-to= dan URL download sertifikat): tunnel
terbuat tetapi is not pernah bisa tersambung, tanpa galat di pintu
masuk. Kelas yang sama dengan A175-1 (host OLT).

A178-2: subnet VPN menerima 0.0.0.0/0 (menelan semua route tunnel
masa depan lewat cek overlap), network multicast/reserved/
loopback, dan /31-/32 yang is not menyisakan alamat for server
plus satu klien OpenVPN.

B178-1: CIDR pool IP menerima network not unicast; pool
224.0.0.0/24 menawarkan 224.0.0.1 sebagai next_free_ip dan pool
0.0.0.0/0 menawarkan 0.0.0.1, alamat yang is not pernah bisa
dipasang ke ONU (trio statis menolaknya di hilir dengan sebab
yang is not menunjuk pool-nya). ACL remote TIDAK ikut dibatasi:
0.0.0.0/0 on ACL berarti semua sumber, pilihan operator yang
sah.
"""

import pytest
from pydantic import ValidationError

from app.core.exceptions import ConflictError, ValidationAppError
from app.schemas.network_masters import IpPoolIn, IpPoolPatch, RemoteAclIn
from app.services.network_master_service import _validate_pool_values
from app.services.vpn_service import validate_settings

_BASE = {"enabled": True, "server_host": "", "port": 1194,
         "subnet": "10.198.198.0/24"}


def _settings(**patch):
    value = dict(_BASE)
    value.update(patch)
    return validate_settings(value)


# --- A178-1: server_host VPN -------------------------------------------

@pytest.mark.parametrize("host", [
    "224.0.0.5", "240.0.0.1", "0.0.0.0", "255.255.255.255",
    "127.0.0.1", "999.999.999.999", "256.1.1.1",
])
def test_a178_server_host_bukan_unicast_ditolak(host):
    with pytest.raises(ValidationAppError):
        _settings(server_host=host)


@pytest.mark.parametrize("host", [
    "203.0.113.10", "vpn.example.id", "host-1", "10.0.0.1",
])
def test_a178_server_host_sah_diterima(host):
    assert _settings(server_host=host)["server_host"] == host


def test_a178_server_host_kosong_tetap_sah():
    assert _settings(server_host="")["server_host"] == ""


# --- A178-2: subnet VPN -------------------------------------------------

@pytest.mark.parametrize("subnet", [
    "0.0.0.0/0", "224.0.0.0/4", "240.0.0.0/4", "127.0.0.0/24",
    "10.0.0.0/31", "10.0.0.1/32", "128.0.0.0/1",
])
def test_a178_subnet_vpn_mustahil_ditolak(subnet):
    with pytest.raises(ValidationAppError):
        _settings(subnet=subnet)


@pytest.mark.parametrize("subnet,expected", [
    ("10.198.198.0/24", "10.198.198.0/24"),
    ("10.198.198.5/24", "10.198.198.0/24"),  # normalisasi lama dipertahankan
    ("100.64.0.0/24", "100.64.0.0/24"),     # CGNAT sah untuk VPN
    ("10.0.0.0/30", "10.0.0.0/30"),         # server + 1 klien
    ("192.168.0.0/16", "192.168.0.0/16"),
])
def test_a178_subnet_vpn_sah_diterima(subnet, expected):
    assert _settings(subnet=subnet)["subnet"] == expected


# --- B178-1: CIDR pool IP ----------------------------------------------

@pytest.mark.parametrize("cidr", [
    "0.0.0.0/0", "224.0.0.0/24", "240.0.0.0/24", "127.0.0.0/24",
    "255.255.255.255/32",
])
def test_b178_cidr_pool_bukan_unicast_ditolak_skema(cidr):
    with pytest.raises(ValidationError):
        IpPoolIn(name="Pool", cidr=cidr)


@pytest.mark.parametrize("cidr", ["224.0.0.0/24", "0.0.0.0/0"])
def test_b178_cidr_pool_bukan_unicast_ditolak_patch_dan_service(cidr):
    with pytest.raises(ValidationError):
        IpPoolPatch(cidr=cidr)
    with pytest.raises(ValidationAppError):
        _validate_pool_values({"cidr": cidr}, allocation=True)


@pytest.mark.parametrize("cidr", [
    "192.168.1.0/24", "10.0.0.0/31", "10.0.0.1/32", "100.64.0.0/24",
])
def test_b178_cidr_pool_sah_diterima(cidr):
    assert IpPoolIn(name="Pool", cidr=cidr).cidr == cidr


def test_b178_cidr_pool_host_bits_dan_ipv6_tetap_ditolak():
    with pytest.raises(ValidationError):
        IpPoolIn(name="Pool", cidr="192.168.1.5/24")
    with pytest.raises(ValidationError):
        IpPoolIn(name="Pool", cidr="2001:db8::/32")


def test_b178_acl_semua_sumber_tetap_sah():
    # ACL 0.0.0.0/0 = semua sumber: pilihan operator sah, tidak
    # ikut dibatasi aturan alokasi pool.
    assert RemoteAclIn(name="Semua", cidr="0.0.0.0/0").cidr == "0.0.0.0/0"
    _validate_pool_values({"cidr": "0.0.0.0/0"})


# --- A178-5: route VPN ---------------------------------------------------

from app.services.vpn_service import _validate_routes


@pytest.mark.parametrize("routes", [
    [" "], [""], ["192.168.1.5/24"], ["127.0.0.0/8"], ["224.0.0.0/4"],
    ["240.0.0.0/4"], ["0.0.0.0/0"],
])
def test_a178_route_vpn_mustahil_ditolak(routes):
    with pytest.raises(ValidationAppError):
        _validate_routes(routes)


def test_a178_route_vpn_sah_diterima_dan_dedup():
    assert _validate_routes(["192.168.1.0/24", "192.168.1.0/24",
                             "10.10.0.0/16"]) == ["10.10.0.0/16",
                                                  "192.168.1.0/24"]
    assert _validate_routes([]) == []
    assert _validate_routes(None) == []


# --- B178-6: aritmetika pool IP ------------------------------------------

import ipaddress
from types import SimpleNamespace

from app.services.network_master_service import _pool_out


def test_b178_pool_used_ditambah_free_sama_dengan_total():
    pool = SimpleNamespace(
        id=1, name="Pool", cidr="192.168.1.0/24", kind="wan",
        olt_id=None, gateway="192.168.1.1", note=None)
    used = {ipaddress.IPv4Address(f"192.168.1.{n}") for n in range(2, 12)}
    out = _pool_out(pool, used)
    assert out.total_addresses == 254
    # Gateway menempati satu alamat host: terhitung terpakai,
    # bukan hilang dari penjumlahan used+free.
    assert out.used_addresses == 11
    assert out.used_addresses + out.free_addresses == out.total_addresses
    assert out.next_free_ip == "192.168.1.12"


def test_b178_pool_tanpa_gateway_tetap_benar():
    pool = SimpleNamespace(
        id=1, name="Pool", cidr="192.168.1.0/30", kind="wan",
        olt_id=None, gateway=None, note=None)
    out = _pool_out(pool, {ipaddress.IPv4Address("192.168.1.1")})
    assert (out.total_addresses, out.used_addresses,
            out.free_addresses) == (2, 1, 1)


# --- A178-3: string profil authorize tidak dibuang diam-diam -------------

from app.schemas.onu import AuthorizeBody
from app.services import onu_service


def _authorize_fakes178(monkeypatch, profiles=None, splitter=None,
                        attached=0):
    profiles = profiles or {}

    async def fake_exists_active(_db, _olt_id, _scope):
        return True

    async def fake_try_lock(_db, _olt_id, timeout_ms=None, **_kw):
        return SimpleNamespace(id=1, is_active=True, deleted_at=None,
                               max_onu_per_port=128), True

    async def fake_pending(_db, _olt_id, _serial):
        return SimpleNamespace(pon_port_id=1)

    async def fake_false(*_args, **_kwargs):
        return False

    monkeypatch.setattr(onu_service.olt_repo, "exists_active", fake_exists_active)
    # Putaran 298: authorize menilai ulang scope terkunci.
    monkeypatch.setattr(onu_service.olt_repo, "exists_active_share",
                        fake_exists_active)
    monkeypatch.setattr(onu_service.olt_repo, "try_lock_olt", fake_try_lock)
    monkeypatch.setattr(onu_service.onu_repo, "get_pending", fake_pending)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id",
                        fake_false)

    async def fake_lock_profiles(_db, ids):
        # Kunci FOR SHARE profil authorize (putaran 297):
        # fake mengembalikan profil yang diminta dari peta.
        return {i: profiles[i] for i in ids if i in profiles}

    monkeypatch.setattr(onu_service.onu_repo,
                        "lock_speed_profiles_share", fake_lock_profiles)

    class _Db:
        async def get(self, model, pk):
            return profiles.get(pk)

        async def scalar(self, stmt):
            text = str(stmt).lower()
            if "count" in text:
                return attached
            if "from splitters" in text:
                return splitter
            return None

    return _Db()


def _authorize_body178(**overrides):
    values = {
        "olt_id": 1, "serial_number": "HWTC17800001",
        "customer_id": "CUST178", "customer_name": "Customer",
    }
    values.update(overrides)
    return AuthorizeBody(**values)


def _profile178(pid, direction, device_id):
    return SimpleNamespace(id=pid, direction=direction, is_active=True,
                           olt_id=None, device_profile_id=device_id)


async def test_a178_authorize_line_profile_tanpa_profil_ditolak(monkeypatch):
    db = _authorize_fakes178(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="line_profile_id"):
        await onu_service._check_authorize(
            db, _authorize_body178(line_profile_id="DL-100"), user)


async def test_a178_authorize_line_profile_tidak_cocok_ditolak(monkeypatch):
    db = _authorize_fakes178(
        monkeypatch, profiles={7: _profile178(7, "download", "DL-50")})
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="line_profile_id"):
        await onu_service._check_authorize(
            db, _authorize_body178(download_speed_profile_id=7,
                                   line_profile_id="DL-100"), user)


async def test_a178_authorize_srv_profile_tidak_cocok_ditolak(monkeypatch):
    db = _authorize_fakes178(
        monkeypatch, profiles={8: _profile178(8, "upload", "UP-20")})
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="srv_profile_id"):
        await onu_service._check_authorize(
            db, _authorize_body178(upload_speed_profile_id=8,
                                   srv_profile_id="UP-100"), user)


async def test_a178_authorize_pasangan_profil_cocok_lolos(monkeypatch):
    db = _authorize_fakes178(monkeypatch, profiles={
        7: _profile178(7, "download", "DL-50"),
        8: _profile178(8, "upload", "UP-20")})
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    pending = await onu_service._check_authorize(
        db, _authorize_body178(download_speed_profile_id=7,
                               upload_speed_profile_id=8,
                               line_profile_id="DL-50",
                               srv_profile_id="UP-20"), user)
    assert pending.pon_port_id == 1


# --- B178-3: kapasitas splitter menghitung ONU menempel -------------------

def _splitter178(capacity=2):
    return SimpleNamespace(id=10, olt_id=None, pon_port_id=None,
                           zone_id=None, capacity=capacity)


async def test_b178_authorize_splitter_penuh_tanpa_port_ditolak(monkeypatch):
    db = _authorize_fakes178(monkeypatch, splitter=_splitter178(),
                             attached=2)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ConflictError, match="capacity"):
        await onu_service._check_authorize(
            db, _authorize_body178(splitter_id=10), user)


async def test_b178_authorize_splitter_penuh_berport_ditolak(monkeypatch):
    # Dua ONU menempel (satu tanpa port): port 2 bebas secara
    # bentrok, tetapi jumlah menempel sudah mencapai kapasitas.
    db = _authorize_fakes178(monkeypatch, splitter=_splitter178(),
                             attached=2)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ConflictError, match="capacity"):
        await onu_service._check_authorize(
            db, _authorize_body178(splitter_id=10, splitter_port=2), user)


async def test_b178_authorize_splitter_masih_muat_lolos(monkeypatch):
    db = _authorize_fakes178(monkeypatch, splitter=_splitter178(),
                             attached=1)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    pending = await onu_service._check_authorize(
        db, _authorize_body178(splitter_id=10), user)
    assert pending.pon_port_id == 1


# --- A178-4: trio statis TR-069 dinilai sebagai kesatuan ------------------

from app.services.tr069_service import _validate_set_params


_WAN_IP_BASE178 = ("InternetGatewayDevice.WANDevice.1."
                   "WANConnectionDevice.1.WANIPConnection.1")


def _set_params178(section, fields):
    payload = {"section": section, "fields": dict(fields)}
    if section == "ip":
        payload["base_path"] = _WAN_IP_BASE178
    return _validate_set_params(payload)


def test_a178_tr069_ip_gateway_di_luar_subnet_ditolak():
    with pytest.raises(ValidationAppError):
        _set_params178("ip", {"external_ip": "10.0.0.5",
                              "subnet_mask": "255.255.255.0",
                              "gateway": "192.168.1.1"})


def test_a178_tr069_ip_sama_gateway_ditolak():
    with pytest.raises(ValidationAppError):
        _set_params178("ip", {"external_ip": "10.0.0.1",
                              "subnet_mask": "255.255.255.0",
                              "gateway": "10.0.0.1"})


def test_a178_tr069_ip_adalah_broadcast_ditolak():
    with pytest.raises(ValidationAppError):
        _set_params178("ip", {"external_ip": "10.0.0.255",
                              "subnet_mask": "255.255.255.0"})


def test_a178_tr069_ip_trio_sah_dan_parsial_lolos():
    _set_params178("ip", {"external_ip": "10.0.0.5",
                          "subnet_mask": "255.255.255.0",
                          "gateway": "10.0.0.1"})
    # Suntingan parsial satu field tidak bisa dinilai trio-nya.
    _set_params178("ip", {"gateway": "192.168.1.1"})


def test_a178_tr069_lan_dhcp_rentang_di_luar_subnet_ditolak():
    with pytest.raises(ValidationAppError):
        _set_params178("lan_dhcp", {"lan_ip": "192.168.1.1",
                                    "lan_subnet": "255.255.255.0",
                                    "dhcp_start": "10.0.0.10",
                                    "dhcp_end": "10.0.0.20"})


def test_a178_tr069_lan_dhcp_sah_lolos():
    _set_params178("lan_dhcp", {"lan_ip": "192.168.1.1",
                                "lan_subnet": "255.255.255.0",
                                "dhcp_start": "192.168.1.10",
                                "dhcp_end": "192.168.1.20"})
