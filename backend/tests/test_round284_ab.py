"""Putaran 284 A/B — kandidat sisa putaran 283 dituntaskan.

A284-1: OnuTypeOut tidak membawa preset_count, jadi halaman
ONU Types menembak daftar preset terpisah dan menebak
pemakaian tipe dari sana (termasuk keadaan "belum terverifikasi"
saat daftar itu gagal). Kini preset_count ikut respons tipe,
satu GROUP BY untuk seluruh daftar, ter-scope pemilik sama
seperti daftar preset (Superadmin total global yang dijaga
guard ganti nama/nonaktif/hapus).

A284-2: batas kata sandi auth dinilai per code point di
backend (len Python + max_length Pydantic), sama dengan
frontend sesudah putaran 283. Kandidat "masih UTF-16" tidak
terbukti di backend; tes ini mengunci paritasnya supaya
kata sandi astral 128 code point (256 unit UTF-16) tidak
ditolak dan 129 code point tetap ditolak.

B284-1: derive TR-069 hanya menyimpan token pertama
DNSServers ke wan_dns; DNS sekunder perangkat hilang dari
simpanan dan simpan static berikutnya mengirim primer saja
sehingga sekunder terhapus di perangkat. Kini sisa daftar
disimpan di wan_dns_secondary (migrasi e2130a000060), simpan
TR-069 dengan primer tak berubah mengirim daftar utuh
kembali, primer diganti mengosongkan sekunder, dan simpan
OMCI (primary-dns saja) mengosongkannya.

B284-2: kandidat static CLI ber-gateway sentinel 0.0.0.0
(perangkat terbukti tanpa gateway) menjawab trio None,
sehingga gateway simpanan lama bertahan menempel pada IP
baru dan modal mem-prefill gateway yang tidak ada di
perangkat. Kini mask sah disimpan dan gateway dikosongkan;
trio mustahil lain (gateway di luar subnet, IP
network/broadcast) tetap tidak disimpan.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.repositories import master_data_repo
from app.schemas.auth import LoginRequest, SetupRequest
from app.schemas.master_data import OnuTypeOut
from app.schemas.onu import OnuDetail
from app.schemas.user import UserCreate, UserUpdate
from app.services import onu_action_service, sync_service, tr069_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


def test_b284_1_satu_head_alembic():
    import re
    from pathlib import Path

    revisions, downs = set(), set()
    for path in Path("alembic/versions").glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676


# --- A284-2: paritas code point batas kata sandi -----------------------------

_ASTRAL = "\U0001F600"  # 1 code point, 2 unit UTF-16, 4 byte UTF-8


def test_a284_2_password_astral_128_code_point_lolos():
    pw = _ASTRAL * 128
    assert len(pw) == 128
    LoginRequest(username="admin", password=pw)
    SetupRequest(username="admin", full_name="Admin",
                 password=pw, password_confirm=pw)
    UserCreate(username="op1", full_name="Op", password=pw, role="user")
    UserUpdate(password=pw)


def test_a284_2_password_129_code_point_ditolak():
    pw = _ASTRAL * 129
    with pytest.raises(ValidationError):
        LoginRequest(username="admin", password=pw)
    with pytest.raises(ValidationError):
        SetupRequest(username="admin", full_name="Admin",
                     password=pw, password_confirm=pw)
    with pytest.raises(ValidationError):
        UserCreate(username="op1", full_name="Op", password=pw,
                   role="user")
    with pytest.raises(ValidationError):
        UserUpdate(password=pw)


def test_a284_2_ganti_password_code_point():
    from app.routers.auth import ChangePasswordRequest

    ChangePasswordRequest(old_password=_ASTRAL * 128,
                          new_password=_ASTRAL * 128)
    with pytest.raises(ValidationError):
        ChangePasswordRequest(old_password="lama",
                              new_password=_ASTRAL * 129)


# --- A284-1: preset_count di OnuTypeOut --------------------------------------


def test_a284_1_schema_preset_count():
    field = OnuTypeOut.model_fields["preset_count"]
    assert field.default == 0
    out = OnuTypeOut(
        id=1, pon_type="gpon", name="F609", eth_ports=4, wifi_ssids=4,
        voip_ports=1, catv=False, capability="bridging_routing",
        allow_custom_profiles=False, is_active=True, onu_count=3,
        preset_count=2)
    assert out.preset_count == 2


class _CaptureDb:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return [(7, 2), (9, 1)]


@pytest.mark.asyncio
async def test_a284_1_preset_counts_satu_group_by_ter_scope():
    db = _CaptureDb()
    counts = await master_data_repo.preset_counts_by_type(db, owner_id=5)
    assert counts == {7: 2, 9: 1}
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "GROUP BY onu_presets.onu_type_id" in sql
    assert "onu_presets.owner_id" in sql
    assert "count(onu_presets.onu_type_id)" in sql


@pytest.mark.asyncio
async def test_a284_1_preset_counts_superadmin_tanpa_scope():
    db = _CaptureDb()
    await master_data_repo.preset_counts_by_type(db, owner_id=None)
    sql = _sql(db.statements[0])
    assert "onu_presets.owner_id =" not in sql


@pytest.mark.asyncio
async def test_a284_1_list_onu_types_membawa_preset_count(monkeypatch):
    from app.services import master_data_service

    t = SimpleNamespace(
        id=7, pon_type="gpon", name="F609", eth_ports=4, wifi_ssids=4,
        voip_ports=1, catv=False, capability="bridging_routing",
        allow_custom_profiles=False, is_active=True)
    t2 = SimpleNamespace(
        id=9, pon_type="gpon", name="F660", eth_ports=4, wifi_ssids=2,
        voip_ports=1, catv=False, capability="bridging_routing",
        allow_custom_profiles=False, is_active=True)

    # Putaran 556 E: preset_count datang bersama baris halaman
    # dari statement yang sama, bukan GROUP BY terpisah.
    async def fake_types(db, q, active_only, scope=None, pon_type=None,
                         *, limit, offset, preset_owner_id=None):
        assert preset_owner_id is None  # user None = jalur Superadmin
        return [(t, 3, 2), (t2, 0, 0)], 2

    monkeypatch.setattr(master_data_service.repo,
                        "list_onu_types_with_total", fake_types)
    outs = (await master_data_service.list_onu_types_page(None, None, False))[0]
    assert [(o.id, o.onu_count, o.preset_count) for o in outs] == [
        (7, 3, 2), (9, 0, 0)]


# --- B284-2: trio static gateway sentinel ------------------------------------


def test_b284_2_gateway_sentinel_mask_disimpan_gateway_kosong():
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50", "255.255.255.0",
         "0.0.0.0", "8.8.8.8")) == ("255.255.255.0", None, "8.8.8.8")
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50", "255.255.255.0",
         None, None)) == ("255.255.255.0", None, None)


def test_b284_2_gateway_sentinel_trio_mustahil_tetap_ditolak():
    # IP network/broadcast dan mask tidak kontigu bukan trio sah.
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.0", "255.255.255.0",
         "0.0.0.0", None)) is None
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.255", "255.255.255.0",
         "0.0.0.0", None)) is None
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50", "255.255.0.255",
         "0.0.0.0", None)) is None
    # Gateway terisi di luar subnet tetap mustahil (perilaku lama).
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50", "255.255.255.0",
         "10.0.0.1", None)) is None


# --- B284-1: DNS sekunder TR-069 ---------------------------------------------


def _v(value):
    return {"_value": value}


def _static_device(dns="8.8.8.8,1.1.1.1,9.9.9.9"):
    wcd = {
        "2": {"WANIPConnection": {"1": {
            "Name": _v("2_INTERNET_R_VID_200"),
            "Enable": _v(True),
            "ConnectionStatus": _v("Connected"),
            "ConnectionType": _v("IP_Routed"),
            "AddressingType": _v("Static"),
            "ExternalIPAddress": _v("172.29.97.50"),
            "SubnetMask": _v("255.255.255.0"),
            "DefaultGateway": _v("172.29.97.1"),
            "DNSServers": _v(dns),
            "VLANID": _v(200),
        }}},
    }
    return {"InternetGatewayDevice": {
        "WANDevice": {"1": {"WANConnectionDevice": wcd}}}}


def _onu():
    return SimpleNamespace(
        id=7, olt_id=3,
        onu_mode=None, wan_mode=None, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address=None, wan_vlan=None,
        ip_address=None, mgmt_ip_mode=None, wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
        mgmt_subnet_mask=None, mgmt_gateway=None)


def test_b284_1_derive_menyimpan_dns_sekunder():
    derived = tr069_service._derive_from_device(_static_device())
    assert derived["wan_dns"] == "8.8.8.8"
    assert derived["wan_dns_secondary"] == "1.1.1.1,9.9.9.9"
    onu = _onu()
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_dns == "8.8.8.8"
    assert onu.wan_dns_secondary == "1.1.1.1,9.9.9.9"


def test_b284_1_derive_satu_dns_mengosongkan_sekunder():
    onu = _onu()
    onu.wan_dns = "8.8.8.8"
    onu.wan_dns_secondary = "1.1.1.1"
    derived = tr069_service._derive_from_device(
        _static_device(dns="8.8.8.8"))
    assert derived["wan_dns_secondary"] is None
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_dns_secondary is None


def test_b284_1_mode_bukan_static_mengosongkan_sekunder():
    onu = _onu()
    onu.wan_dns = "8.8.8.8"
    onu.wan_dns_secondary = "1.1.1.1"
    assert tr069_service.apply_derived_wan(
        onu, {"wan_mode": "dhcp"}) is True
    assert onu.wan_dns is None
    assert onu.wan_dns_secondary is None


def test_b284_1_detail_schema_membawa_dns_sekunder():
    assert "wan_dns_secondary" in OnuDetail.model_fields


def test_b284_1_writeback_omci_mengosongkan_sekunder():
    onu = SimpleNamespace(
        onu_mode=None, wan_mode=None, wan_vlan=None,
        wan_remote_access=None, wan_ip_address=None,
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        wan_dns_secondary="1.1.1.1", pppoe_username=None,
        pppoe_password_enc=None)
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "routing", "wan_mode": "static",
        "wan_vlan": 200, "wan_remote": False,
        "wan_ip": "172.29.97.50", "subnet_mask": "255.255.255.0",
        "gateway": "172.29.97.1", "dns": "8.8.8.8"})
    assert onu.wan_dns == "8.8.8.8"
    assert onu.wan_dns_secondary is None


class _FakeDb:
    async def commit(self):
        pass


class _WanClient:
    def __init__(self, device):
        self.device = device
        self.calls = []

    async def get_device(self, _id):
        return self.device

    async def set_params(self, _id, params):
        self.calls.append(params)
        return False

    async def add_object(self, _id, _path):
        return True


def _sent_dns(client):
    values = []
    for call in client.calls:
        for path, val in call.items():
            if path.endswith(".DNSServers"):
                values.append(val[0] if isinstance(val, list | tuple)
                              else val)
    return values


@pytest.mark.asyncio
async def test_b284_1_simpan_tr069_primer_sama_mempertahankan_sekunder(monkeypatch):
    async def _no_dup(db, onu, fields, lock=False):
        return None

    monkeypatch.setattr(tr069_service, "_reject_duplicate_static_wan_ip",
                        _no_dup)
    onu = _onu()
    onu.wan_dns = "8.8.8.8"
    onu.wan_dns_secondary = "1.1.1.1,9.9.9.9"
    client = _WanClient(_static_device())
    res = await tr069_service._run_wan_mode(_FakeDb(), onu, client,
                                            "dev1", {
        "onu_mode": "routing", "wan_mode": "static",
        "wan_ip": "172.29.97.50", "subnet_mask": "255.255.255.0",
        "gateway": "172.29.97.1", "dns": "8.8.8.8",
        "wan_vlan": 200})
    assert not res["failed"]
    assert _sent_dns(client) == ["8.8.8.8,1.1.1.1,9.9.9.9"]
    assert onu.wan_dns_secondary == "1.1.1.1,9.9.9.9"


@pytest.mark.asyncio
async def test_b284_1_simpan_tr069_primer_diganti_sekunder_dibuang(monkeypatch):
    async def _no_dup(db, onu, fields, lock=False):
        return None

    monkeypatch.setattr(tr069_service, "_reject_duplicate_static_wan_ip",
                        _no_dup)
    onu = _onu()
    onu.wan_dns = "8.8.8.8"
    onu.wan_dns_secondary = "1.1.1.1"
    client = _WanClient(_static_device())
    res = await tr069_service._run_wan_mode(_FakeDb(), onu, client,
                                            "dev1", {
        "onu_mode": "routing", "wan_mode": "static",
        "wan_ip": "172.29.97.50", "subnet_mask": "255.255.255.0",
        "gateway": "172.29.97.1", "dns": "9.9.9.9",
        "wan_vlan": 200})
    assert not res["failed"]
    assert _sent_dns(client) == ["9.9.9.9"]
    assert onu.wan_dns == "9.9.9.9"
    assert onu.wan_dns_secondary is None
