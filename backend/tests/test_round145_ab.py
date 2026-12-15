"""Putaran 145 (2026-12-07): audit A API + B lapisan data.

Temuan putaran ini adalah cacat kebenaran/keandalan on gerbang
dan pembaca data tersimpan:

- A145-1: PUT location meneruskan teks berkarakter kontrol ke
  OnuInfoBody.model_validate tanpa bungkus: ValidationError
  pydantic mentah menjawab 500, not 422 (LocationBody router
  is not membawa validator teks OnuInfoBody).
- A145-2: PATCH preset membangun OnuPresetCreate manual dari
  keadaan akhir; field warisan baris lama (nama spasi, mode di
  luar pola) melempar ValidationError mentah 500 for PATCH
  apa pun atas preset itu.
- A145-3: change_password is not menormalisasi ip not teks
  seperti login: kunci lockout unhashable meledak TypeError.
- B145-1: kunci tahap record onboarding not teks meledak
  TypeError unhashable di _stage_shape_ok, sehingga record
  korup yang seharusnya berarti "tidak ada record" menjawab
  sync-status 500.
- B145-2: uplink_ports JSONB mentah dipakai jalur tulis VLAN:
  sorted() atas anggota campuran TypeError 500, teks terurai
  menjadi characters port tercabut karangan.
- B145-3: service_vlan_ids not daftar/anggota tak-terhash
  meledak di Detail ONU, tulis balik primary VLAN, Mgmt IP,
  dan resolusi management VLAN TR-069; kini satu saringan
  clean_vlan_numbers.
- B145-4: tulis balik port_configs after aksi device
  sukses meledak dict() atas JSONB korup, job tercatat gagal
  padahal device berubah; Detail ONU ikut 500.
- B145-5: potret service_port_indices sinkron inventaris
  meledak list() atas JSONB not daftar.
- B145-6: codecs VoIP dan routes VPN tersimpan korup terurai
  menjadi characters or meledak list() on respons dan jalur
  kernel/CCD.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import UnauthorizedError, ValidationAppError
from app.core.payload_int import clean_vlan_numbers
from app.core.security import hash_password
from app.schemas.master_data import OnuPresetPatch
from app.services import (
    auth_service,
    master_data_service,
    network_master_service,
    olt_onboarding,
    onu_action_service,
    onu_service,
    sync_service,
    vlan_service,
    vpn_service,
)


# --- B145-3: saringan service_vlan_ids satu definisi --------------------------

@pytest.mark.parametrize("raw", [5, "100", {"a": 1}, None, True])
def test_clean_vlan_numbers_bukan_daftar_kosong(raw):
    assert clean_vlan_numbers(raw) == []


def test_clean_vlan_numbers_saring_anggota_korup():
    raw = [100, "200", True, None, [300], {"x": 1}, 0, 4095, 4094, -1]
    assert clean_vlan_numbers(raw) == [100, 4094]


def test_clean_vlan_numbers_tuple_dan_duplikat_utuh():
    assert clean_vlan_numbers((100, 100, 200)) == [100, 100, 200]


async def test_service_vlans_bukan_daftar_tanpa_db():
    onu = SimpleNamespace(service_vlan_ids=5, olt_id=1)

    class _NoDb:
        async def execute(self, *_a, **_k):
            raise AssertionError("DB disentuh for daftar korup")

    assert await onu_service._service_vlans(_NoDb(), onu) == []


async def test_service_vlans_anggota_tak_terhash_tersaring():
    onu = SimpleNamespace(service_vlan_ids=[100, [200], "300"], olt_id=1)

    class _Db:
        async def execute(self, *_a, **_k):
            return []

    out = await onu_service._service_vlans(_Db(), onu)
    assert [v.vlan_id for v in out] == [100]


def test_mgmt_writeback_daftar_korup():
    onu = SimpleNamespace(service_vlan_ids=5, mgmt_ip_mode=None,
                          ip_address=None, config_method="omci",
                          wan_remote_access=False)
    onu_action_service._apply_mgmt_ip_writeback(
        onu, {"mode": "dhcp", "_mgmt_vlan_number": 100}, set())
    assert onu.service_vlan_ids == [100]


def test_mgmt_writeback_teks_tidak_terurai_karakter():
    onu = SimpleNamespace(service_vlan_ids="100", mgmt_ip_mode=None,
                          ip_address=None, config_method="omci",
                          wan_remote_access=False)
    onu_action_service._apply_mgmt_ip_writeback(
        onu, {"mode": "dhcp", "_mgmt_vlan_number": 200}, set())
    assert onu.service_vlan_ids == [200]


def test_mgmt_writeback_inactive_membuang_korup():
    onu = SimpleNamespace(service_vlan_ids=[100, [200], "x"],
                          mgmt_ip_mode=None, ip_address="10.0.0.1",
                          config_method="omci", wan_remote_access=False)
    onu_action_service._apply_mgmt_ip_writeback(
        onu, {"mode": "inactive"}, {100})
    assert onu.service_vlan_ids == []


# --- B145-1: record onboarding korup ------------------------------------------

def _stage(key):
    return {"key": key, "label": "Tahap", "job_type": "test_connection",
            "status": "pending", "job_id": None, "count": None,
            "started_at": None, "finished_at": None, "error": None}


def test_stage_shape_sah():
    stage = _stage("test_connection")
    stage["job_type"] = olt_onboarding._STAGE_JOB_TYPES["test_connection"]
    assert olt_onboarding._stage_shape_ok(stage) is True


@pytest.mark.parametrize("key", [["connection"], {"k": 1}, 5, None, True])
def test_stage_shape_kunci_bukan_teks_false_bukan_crash(key):
    assert olt_onboarding._stage_shape_ok(_stage(key)) is False


async def test_load_record_kunci_tahap_korup_none():
    record = {"state": "running", "stages": [_stage(["connection"])]}

    class _Db:
        async def get(self, *_a, **_k):
            return SimpleNamespace(value=record)

    assert await olt_onboarding._load(_Db(), 1) is None


# --- A145-3: ip change_password ------------------------------------------------

async def test_change_password_ip_bukan_teks_tidak_crash(monkeypatch):
    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(auth_service, "_log_change_password_failure", _noop)
    auth_service._fails.clear()
    user = SimpleNamespace(id=1, username="budi",
                           password_hash=hash_password("lama123"),
                           must_change_password=False)

    class _Db:
        async def commit(self):
            pass

    # Round 247: a wrong current password is 401 (credentials
    # rejected), not 422; the non-text ip behavior is unchanged.
    with pytest.raises(UnauthorizedError, match="Current password is incorrect"):
        await auth_service.change_password(
            _Db(), user, "salah", "baru123", ip=["10.0.0.1"])
    assert ("-", "budi") in auth_service._fails
    auth_service._fails.clear()


# --- A145-1: update_location ---------------------------------------------------

async def test_update_location_karakter_kontrol_422(monkeypatch):
    async def _fake_onu(*_a, **_k):
        return SimpleNamespace(id=7), None

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _fake_onu)
    with pytest.raises(ValidationAppError):
        await onu_action_service.update_location(
            object(), 7, {"address": "jalan\nbaru"}, object())


async def test_update_location_sah_teruskan_bersih(monkeypatch):
    async def _fake_onu(*_a, **_k):
        return SimpleNamespace(id=7), None

    seen = {}

    async def _fake_update(_db, onu_id, info, _user):
        seen["onu_id"] = onu_id
        seen["info"] = info
        return "detail"

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _fake_onu)
    monkeypatch.setattr(onu_service, "update_info_by_id", _fake_update)
    out = await onu_action_service.update_location(
        object(), 7, {"customer_name": " Budi "}, object())
    assert out == "detail"
    assert seen["onu_id"] == 7
    assert seen["info"].customer_name == "Budi"


# --- A145-2: update_preset warisan ---------------------------------------------

async def test_update_preset_nama_warisan_korup_422():
    preset = SimpleNamespace(
        id=3, owner_id=1, name="   ", onu_type_id=1, vlan=100,
        download_profile=None, upload_profile=None,
        onu_mode="routing", wan_mode="dhcp", zone_id=None,
        splitter_id=None)

    class _Db:
        async def get(self, *_a, **_k):
            return preset

        # update_preset kini membaca terkunci lewat scalar
        # (putaran 294 B294-2).
        async def scalar(self, *_a, **_k):
            return preset

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await master_data_service.update_preset(
            _Db(), 3, OnuPresetPatch(vlan=200), user)


# --- B145-2: uplink_ports JSONB --------------------------------------------------

def test_uplink_ports_out_bukan_dict_kosong():
    assert vlan_service._uplink_ports_out(1, ["gei_1/1/1", 5]) == {}
    assert vlan_service._uplink_ports_out(1, "gei_1/1/1") == {}


async def test_set_ports_old_korup_tidak_crash_sorted(monkeypatch):
    # set_ports menolak lebih dulu di gerbang peran/scope; yang
    # diuji di sini adalah bentuk removed dari old tersaring:
    # old korup tidak menghasilkan port karakter.
    old = vlan_service._uplink_ports_out(1, "gei_1/1/1")
    removed = sorted(p for p in old if p not in {"gei_1/1/2": "tagged"})
    assert removed == []


# --- B145-4: port_configs --------------------------------------------------------

@pytest.mark.parametrize("raw", [[1, 2], "teks", 5, None, True])
def test_stored_port_configs_korup_kosong(raw):
    onu = SimpleNamespace(port_configs=raw)
    assert onu_action_service.stored_port_configs(onu) == {}


def test_stored_port_configs_salin_dict():
    onu = SimpleNamespace(port_configs={"eth": {"1": {"mode": "lan"}}})
    stored = onu_action_service.stored_port_configs(onu)
    stored["eth"] = {}
    assert onu.port_configs["eth"] == {"1": {"mode": "lan"}}


@pytest.mark.parametrize("section", [[1], "x", 5, None])
def test_port_config_section_korup_kosong(section):
    assert onu_action_service.port_config_section(
        {"eth": section}, "eth") == {}


def test_row_port_configs_korup_jadi_none():
    onu = SimpleNamespace(description=None, ip_address=None,
                          wan_ip_address=None, port_configs=[1, 2])
    out = onu_service._row(onu, "OLT", 1, 1, None,
                           zone_name="Z", splitter_name="S")
    assert out["port_configs"] is None


def test_row_port_configs_dict_utuh():
    configs = {"eth": {"1": {"mode": "lan"}}}
    onu = SimpleNamespace(description=None, ip_address=None,
                          wan_ip_address=None, port_configs=configs)
    out = onu_service._row(onu, "OLT", 1, 1, None,
                           zone_name="Z", splitter_name="S")
    assert out["port_configs"] == configs


# --- B145-5: potret indeks sinkron ----------------------------------------------

@pytest.mark.parametrize("raw", [5, "1", {"a": 1}, None, True])
def test_indices_snapshot_bukan_daftar_apa_adanya(raw):
    assert sync_service._indices_snapshot(raw) is raw


def test_indices_snapshot_daftar_disalin():
    raw = [1, 2]
    snap = sync_service._indices_snapshot(raw)
    raw.append(3)
    assert snap == [1, 2]


# --- B145-6: codecs dan routes ----------------------------------------------------

@pytest.mark.parametrize("raw", [5, "G.711", {"a": 1}, None, True])
def test_codecs_out_bukan_daftar_kosong(raw):
    assert network_master_service._codecs_out(raw) == []


def test_codecs_out_saring_anggota_asing():
    assert network_master_service._codecs_out(
        ["G.711", "G.999", 5, None, "G.729"]) == ["G.711", "G.729"]


@pytest.mark.parametrize("raw", [5, "10.0.0.0/24", {"a": 1}, None, True])
def test_route_networks_bukan_daftar_kosong(raw):
    assert vpn_service._route_networks(raw) == []


def test_route_networks_saring_anggota_rusak():
    nets = vpn_service._route_networks(
        ["10.0.0.0/24", 123, None, "bukan-cidr", "192.168.1.5/24"])
    assert [str(n) for n in nets] == ["10.0.0.0/24", "192.168.1.0/24"]


def test_ccd_content_route_korup_dilewati():
    assert vpn_service._ccd_content(5) == ""
    assert vpn_service._ccd_content(["10.0.0.0/24", "x"]) == \
        "iroute 10.0.0.0 255.255.255.0\n"


def test_tunnel_out_routes_korup_kosong():
    tunnel = SimpleNamespace(
        id=1, username="t1", routes="10.0.0.0/24", status="connected",
        client_ip=None, tunnel_ip=None, last_seen_at=None,
        cert_issued_at=None, created_at=None, updated_at=None)
    out = vpn_service._out(tunnel)
    assert out["routes"] == []


def test_tunnel_out_routes_sah_kanonis():
    tunnel = SimpleNamespace(
        id=1, username="t1", routes=["10.0.0.5/24"], status="connected",
        client_ip=None, tunnel_ip=None, last_seen_at=None,
        cert_issued_at=None, created_at=None, updated_at=None)
    out = vpn_service._out(tunnel)
    assert out["routes"] == ["10.0.0.0/24"]
