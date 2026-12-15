"""Auto-sinkron perubahan luar (keputusan pemilik 2026-12-03): perubahan nama,
deskripsi, ODP, WAN, profil, dan VLAN yang dilakukan di luar aplikasi (CLI
langsung) masuk otomatis on sinkron berikutnya; edit aplikasi bertahan
selama device is not berubah; stanza unreadable is not mengosongkan apa pun.

Semua fixture sintetis (serial TESTSN...), DB palsu, is not menyentuh device.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.drivers.types import OltInventory, OnuProvisioning, OnuSnapshot, OltProvisioning
from app.models.onu import Onu
from app.services import onboarding_sync, sync_service


class _Olt:
    id = 31
    owner_id = 1
    status = None
    last_sync_at = None
    last_error = None


class _Result:
    rowcount = 1

    def scalars(self):
        return iter(())

    def all(self):
        return list(self.scalars())

    def __iter__(self):
        return iter(())


class _Db:
    """Session minimal: PON 6/1 ada, master VLAN management [231], satu ONU existing."""

    def __init__(self, existing=None, mgmt_vlan_ids=(231,), active_job_ids=()):
        self.existing = existing
        self.mgmt_vlan_ids = mgmt_vlan_ids
        self.active_job_ids = active_job_ids
        self.added: list = []

    async def execute(self, stmt):
        text = str(stmt)
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter([(6, 1, 9)])
        if "FROM vlans" in text:
            class _Rv(_Result):
                def __iter__(self_inner):
                    return iter([SimpleNamespace(id=i, vlan_id=v, type="management",
                                                olt_id=None)
                                 for i, v in enumerate(self.mgmt_vlan_ids, 1)])

                def scalars(self_inner):
                    return iter([SimpleNamespace(id=i, vlan_id=v, type="management",
                                                olt_id=None)
                                 for i, v in enumerate(self.mgmt_vlan_ids, 1)])
            return _Rv()
        if self.existing is not None and "FROM onus" in text:
            existing = self.existing

            class _Ro(_Result):
                def scalars(self_inner):
                    return iter([existing])
            return _Ro()
        if "FROM jobs" in text:
            ids = self.active_job_ids

            class _Rj(_Result):
                def scalars(self_inner):
                    return iter(ids)
            return _Rj()
        if "INSERT INTO onus" in text:
            self.added.append(SimpleNamespace(**stmt.compile().params))
        return _Result()

    async def get(self, model, key):
        # Splitter terpasang tanpa ikatan PON: sah di PON mana pun.
        return SimpleNamespace(id=key, pon_port_id=None)

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 500 + len([o for o in self.added if getattr(o, "id", None) is not None])

    def begin_nested(self):
        # get_or_create master kini insert di dalam savepoint (ketahanan
        # balapan unique); fake cukup menyediakan konteksnya.
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


class _Driver:
    def __init__(self, inv):
        self.inv = inv

    async def fetch_inventory(self):
        return self.inv


def _onu(**kw):
    base = dict(
        id=7, serial_number="TEST00000001", pon_port_id=None, onu_index=None,
        status="unknown", last_sync_at=None, last_seen_at=None, onu_type=None,
        onu_type_id=None, admin_state="enabled", name=None, description=None,
        customer_name=None, device_name=None, device_description=None,
        wan_vlan=None, pppoe_username=None, pppoe_password_enc=None,
        wan_mode=None, onu_mode=None, mgmt_ip_mode=None, ip_address=None,
        wan_ip_address=None, vlan_id=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


async def _adopt(existing, snap, active_job_ids=()):
    inv = OltInventory(onus=[snap], vlan_ids=[])
    return await sync_service._adopt_inventory(
        _Db(existing, active_job_ids=active_job_ids), _Olt(), _Driver(inv),
        datetime.now(UTC))


# --- nama & deskripsi -------------------------------------------------------

async def test_device_name_cleared_via_cli_clears_db_and_customer():
    existing = _onu(name="Nama Lama", customer_name="Nama Lama",
                    device_name="Nama Lama")
    out = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", name=""))
    assert existing.name is None
    assert existing.customer_name is None
    assert existing.device_name is None
    assert out["names_adopted"] == 1


async def test_unread_stanza_never_touches_name_or_description():
    existing = _onu(name="Tetap", description="Tetap juga",
                    device_name="Tetap", device_description="Tetap juga")
    out = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", name=None, description=None))
    assert existing.name == "Tetap"
    assert existing.description == "Tetap juga"
    assert out["names_adopted"] == out["descriptions_adopted"] == 0


async def test_first_sync_after_authorize_keeps_operator_fields():
    # Item 7 antrean test ONU: baris authorize sukses belum punya
    # baseline device_name/device_description (NULL) dan deskripsi
    # perangkat kosong sama dengan form. Sinkron pertama tidak
    # boleh menandainya perubahan luar, karena turunan deskripsi
    # akan mengosongkan zone/splitter/external_id operator.
    existing = _onu(name="test", customer_name="test", description=None,
                    device_name=None, device_description=None,
                    zone_id=146, splitter_id=912, splitter_port=1,
                    external_id="TEST00000001", config_state="success")
    out = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", name="test", description=""))
    assert out["names_adopted"] == out["descriptions_adopted"] == 0
    assert out["description_changed_onu_ids"] == []
    assert (existing.zone_id, existing.splitter_id,
            existing.splitter_port, existing.external_id) == \
        (146, 912, 1, "TEST00000001")
    assert existing.device_name == "test"
    assert existing.device_description is None


async def test_first_sync_same_form_description_is_not_external_change():
    existing = _onu(name="test", description="Rumah test",
                    device_name=None, device_description=None,
                    zone_id=146, external_id="TEST00000001",
                    config_state="success")
    out = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", name="test", description="Rumah test"))
    assert out["descriptions_adopted"] == 0
    assert out["description_changed_onu_ids"] == []
    assert existing.zone_id == 146
    assert existing.device_description == "Rumah test"


async def test_first_sync_device_default_description_keeps_operator():
    # Item 22 antrean test ONU: form authorize tanpa deskripsi
    # tidak mengirim perintah deskripsi, perangkat menyajikan
    # deskripsi bawaannya (ONU-6:106). Observasi pertama dengan
    # baseline NULL bukan perubahan luar: teks diadopsi sebagai
    # baseline, description_changed tidak ditandai, dan pilihan
    # operator form tidak dikosongkan turunan deskripsi.
    existing = _onu(name="test", customer_name="test", description=None,
                    device_name="test", device_description=None,
                    zone_id=146, splitter_id=912, splitter_port=1,
                    external_id="TEST00000001", config_state="success")
    out = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=106, serial_number="TEST00000001",
        status="online", name="test", description="ONU-6:106"))
    assert out["descriptions_adopted"] == 1
    assert out["description_changed_onu_ids"] == []
    assert (existing.zone_id, existing.splitter_id,
            existing.splitter_port, existing.external_id) == \
        (146, 912, 1, "TEST00000001")
    assert existing.description == "ONU-6:106"
    assert existing.device_description == "ONU-6:106"
    # Siklus berikutnya baseline sudah teramati: perubahan
    # deskripsi sungguhan tetap terdeteksi sebagai perubahan.
    out2 = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=106, serial_number="TEST00000001",
        status="online", name="test", description="zone_Baru"))
    assert out2["description_changed_onu_ids"] == [7]


async def test_onu_type_retype_via_cli_relinks_catalog():
    existing = _onu(onu_type="ALL-ONT", onu_type_id=99)
    await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", onu_type="HG8145V5"))
    assert existing.onu_type == "HG8145V5"
    assert existing.onu_type_id != 99  # katalog baru dibuat fake DB (id hasil flush)


# --- WAN --------------------------------------------------------------------

async def test_pppoe_removed_via_cli_clears_credentials_and_follows_dhcp():
    existing = _onu(pppoe_username="pelanggan@isp", pppoe_password_enc=b"x",
                    wan_mode="pppoe", onu_mode="routing", wan_vlan=15)
    out = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", mng_read=True,
        management_ips=[(77, "dhcp", None), (231, "static", "10.31.0.9")]))
    assert existing.pppoe_username is None
    assert existing.pppoe_password_enc is None
    assert existing.wan_mode == "dhcp"  # kandidat WAN non-management
    assert existing.onu_mode == "routing"
    assert existing.wan_vlan is None  # flow 1 tidak ada lagi di stanza terbaca
    assert existing.ip_address == "10.31.0.9"
    assert out["wan_cleared"] == 1


async def test_unread_mng_stanza_keeps_wan_columns():
    existing = _onu(pppoe_username="pelanggan@isp", wan_mode="pppoe", wan_vlan=15,
                    mgmt_ip_mode="static", ip_address="10.31.0.9",
                    wan_ip_address="192.0.2.7")
    await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", mng_read=False, management_ips=None))
    assert existing.pppoe_username == "pelanggan@isp"
    assert existing.wan_vlan == 15
    assert existing.ip_address == "10.31.0.9"
    assert existing.wan_ip_address == "192.0.2.7"


async def test_mgmt_removed_via_cli_clears_mgmt_and_wan_ip():
    existing = _onu(mgmt_ip_mode="static", ip_address="10.31.0.9",
                    wan_ip_address="192.0.2.7")
    await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", mng_read=True, management_ips=[]))
    assert existing.mgmt_ip_mode is None
    assert existing.ip_address is None
    assert existing.wan_ip_address is None


async def test_ambiguous_mgmt_parse_keeps_ip_columns():
    existing = _onu(mgmt_ip_mode="static", ip_address="10.31.0.9",
                    wan_ip_address="192.0.2.7")
    await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=1, serial_number="TEST00000001",
        status="online", mng_read=True, management_ips=None))
    assert existing.ip_address == "10.31.0.9"
    assert existing.wan_ip_address == "192.0.2.7"


# --- turunan deskripsi: ODP/zone berpindah & lepas ---------------------------

def _meta_onu(**kw):
    onu = Onu(olt_id=31, pon_port_id=9, onu_index=1, serial_number="TEST00000001")
    onu.id = 7
    for key, value in kw.items():
        setattr(onu, key, value)
    return onu


async def test_description_change_relinks_splitter_and_zone(monkeypatch):
    zones = {"WILAYAHA": SimpleNamespace(id=11), "WILAYAHB": SimpleNamespace(id=12)}
    splitters = {"WNG-01B0101": SimpleNamespace(id=21), "WNG-01B0202": SimpleNamespace(id=22)}

    async def fake_zone(db, owner_id, name, *, create=True):
        return zones[name]

    async def fake_splitter(db, name, *, zone_id, olt_id, create=True):
        return splitters[name]

    monkeypatch.setattr(onboarding_sync.master_data_service, "get_or_create_zone", fake_zone)
    monkeypatch.setattr(onboarding_sync.master_data_service, "get_or_create_splitter",
                        fake_splitter)

    onu = _meta_onu(
        description="zone_WILAYAHB_descr_Alamat Baru_odb_WNG-01B0202_contact_0812",
        zone_id=11, splitter_id=21, splitter_port=5, address="Alamat Lama",
        contact=None, external_id="EXT-LAMA",
    )
    stats = await onboarding_sync._metadata_from_description(
        _Db(), _Olt(), [onu], create_master=True, description_changed_ids={7})
    assert onu.zone_id == 12
    assert onu.splitter_id == 22
    assert onu.splitter_port is None  # port splitter lama tidak berlaku
    assert onu.address == "Alamat Baru"
    assert onu.contact == "0812"
    assert onu.external_id is None  # token extid hilang -> kolom turunan kosong
    assert stats["relinked_zone"] == stats["relinked_splitter"] == 1


async def test_description_change_without_tokens_unlinks(monkeypatch):
    onu = _meta_onu(description="Jl. Merdeka 10", zone_id=11, splitter_id=21,
                    splitter_port=3, address="Alamat Lama")
    stats = await onboarding_sync._metadata_from_description(
        _Db(), _Olt(), [onu], create_master=True, description_changed_ids={7})
    assert onu.zone_id is None
    assert onu.splitter_id is None
    assert onu.splitter_port is None
    assert onu.address == "Jl. Merdeka 10"  # teks bebas = alamat
    assert stats["relinked_zone"] == stats["relinked_splitter"] == 1


async def test_unchanged_description_keeps_manual_links():
    onu = _meta_onu(description="zone_WILAYAHB_odb_WNG-01B0202", zone_id=99,
                    splitter_id=88, splitter_port=2, address="Alamat operator")
    await onboarding_sync._metadata_from_description(
        _Db(), _Olt(), [onu], create_master=True, description_changed_ids=set())
    assert (onu.zone_id, onu.splitter_id, onu.splitter_port) == (99, 88, 2)
    assert onu.address == "Alamat operator"


# --- provisioning SNMP: profil & VLAN utama mengikuti device -------------

async def test_provisioning_mirrors_profile_and_primary_vlan(monkeypatch):
    onu = _meta_onu(download_speed_profile_id=1, upload_speed_profile_id=2,
                    line_profile_id="PAKET20_DN", srv_profile_id="PAKET20_UP",
                    vlan_id=70, service_vlan_ids=[15])

    async def fake_by_position(db, olt_id, onus):
        return {(6, 1, 1): onu}

    async def fake_profile(db, olt_id, device_name, direction, kbps):
        return SimpleNamespace(id=42)

    monkeypatch.setattr(onboarding_sync, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync.speed_profile_service,
                        "get_or_create_from_device", fake_profile)

    class _ProvDb:
        async def execute(self, stmt):
            class _Rv:
                def scalars(self_inner):
                    return iter([SimpleNamespace(id=71, vlan_id=100, type="management")])

                def all(self_inner):
                    return list(self_inner.scalars())
            return _Rv()

    class _ProvDriver:
        async def fetch_provisioning(self):
            return OltProvisioning(
                profiles=[SimpleNamespace(name="PAKET50_DN", direction="download", kbps=51200)],
                onus=[OnuProvisioning(slot=6, port=1, onu_id=1,
                                      download_profile="PAKET50_DN",
                                      upload_profile=None,
                                      vlan_ids=[100], distance_m=1200)],
                vlan_rows_decoded=1,
            )

    stats = await onboarding_sync._provisioning_from_snmp(
        _ProvDb(), _Olt(), _ProvDriver(), [onu], datetime.now(UTC))
    assert onu.download_speed_profile_id == 42  # profil diganti -> tautan berpindah
    assert onu.upload_speed_profile_id is None  # profil dicabut -> tautan lepas
    assert onu.line_profile_id == "PAKET50_DN"
    assert onu.srv_profile_id is None
    assert onu.service_vlan_ids == [100]
    assert onu.vlan_id is None  # hanya VLAN management tersisa -> utama kosong jujur
    assert stats["filled_download"] == stats["filled_upload"] == stats["filled_vlan"] == 1


async def test_provisioning_skips_profile_mirror_when_catalog_empty(monkeypatch):
    onu = _meta_onu(download_speed_profile_id=1, vlan_id=70, service_vlan_ids=[15])

    async def fake_by_position(db, olt_id, onus):
        return {(6, 1, 1): onu}

    monkeypatch.setattr(onboarding_sync, "_onus_by_position", fake_by_position)

    class _ProvDb:
        async def execute(self, stmt):
            class _Rv:
                def scalars(self_inner):
                    return iter(())

                def all(self_inner):
                    return []
            return _Rv()

    class _ProvDriver:
        async def fetch_provisioning(self):
            # Katalog profil kosong: nama profil tidak bisa diresolusi.
            # Tidak ada baris VLAN ter-decode juga berarti walk VLAN
            # gagal (DECISIONS.md): cermin VLAN dilewati, bukan dicatat
            # sebagai "memang tidak ada service-port".
            return OltProvisioning(
                profiles=[],
                onus=[OnuProvisioning(slot=6, port=1, onu_id=1, vlan_ids=[],
                                      distance_m=900)],
                vlan_rows_decoded=0,
            )

    await onboarding_sync._provisioning_from_snmp(
        _ProvDb(), _Olt(), _ProvDriver(), [onu], datetime.now(UTC))
    assert onu.download_speed_profile_id == 1  # cermin profil dilewati
    assert onu.service_vlan_ids == [15]  # cermin VLAN dilewati (walk gagal)
    assert onu.vlan_id == 70
    assert onu.distance_m == 900


# --- config_state: sembuh dari bukti device, resync gagal tidak meracuni --

async def test_adoption_heals_failed_config_state_from_device_presence():
    existing = _onu(config_state="failed", onu_index=40)
    out = await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=40, serial_number="TEST00000001",
        status="online"))
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_adoption_does_not_heal_while_write_job_active():
    existing = _onu(config_state="configuring", onu_index=40)
    await _adopt(existing, OnuSnapshot(
        slot=6, port=1, onu_id=40, serial_number="TEST00000001",
        status="online"), active_job_ids=(7,))
    assert existing.config_state == "configuring"


async def test_resync_failure_keeps_config_state_authorize_failure_sets_it():
    """_record: kegagalan resync is not menandai ONU sehat sebagai failed;
    kegagalan otorisasi awal tetap menandainya."""
    import pytest

    from app.core.exceptions import CommandRejectedError
    from app.drivers.types import DriverResult
    from app.models.job import Job
    from app.services import onu_service

    class _DbRec:
        def __init__(self):
            self.committed = False

        async def commit(self):
            self.committed = True

        async def flush(self):
            pass

        def add(self, _obj):
            pass

    failed = DriverResult(success=False, raw_command="onu 40 ...",
                          raw_output="%Code 62391", message="rejected")
    onu = SimpleNamespace(id=7, olt_id=31, config_state="success")
    with pytest.raises(CommandRejectedError):
        await onu_service._record(_DbRec(), Job(job_type="resync_onu", created_by=1),
                                  onu, "onu.authorize", failed)
    assert onu.config_state == "success"

    with pytest.raises(CommandRejectedError):
        await onu_service._record(_DbRec(), Job(job_type="authorize_onu", created_by=1),
                                  onu, "onu.authorize", failed)
    assert onu.config_state == "failed"


# --- sinkron metadata cepat via SNMP ------------------------------------------

class _MetaDriver:
    def __init__(self, samples):
        self._samples = samples

    async def fetch_onu_metadata(self):
        return self._samples


def _meta_sample(**kw):
    from app.drivers.types import OnuMetadataSample

    base = dict(slot=6, port=1, onu_id=40, name="Nama Device",
                description="zone_Wonogiri_odb_WNG-01B0907", onu_type="ALL-ONT",
                serial_number="TEST00000001")
    base.update(kw)
    return OnuMetadataSample(**base)


async def _run_metadata(existing, samples, monkeypatch):
    from app.services import onboarding_sync

    async def fake_by_position(_db, _olt_id):
        return {(6, 1, 40): existing}

    derived_calls = []

    async def fake_derived(_db, _olt, _driver, *, create_master=True,
                           description_changed_ids=None,
                           provisioning_exclude_positions=None, claim=None):
        # Posisi yang serialnya tidak cocok/not verified wajib
        # diteruskan sebagai pengecualian cermin provisioning: profil/VLAN
        # ONU device yang salah tidak boleh menempel ke baris posisi itu.
        derived_calls.append((set(description_changed_ids or set()),
                              set(provisioning_exclude_positions or set())))
        return {"relinked_zone": 1, "relinked_splitter": 1}

    async def fake_type(_db, _name):
        return SimpleNamespace(id=99)

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync, "sync_onu_metadata", fake_derived)
    monkeypatch.setattr(sync_service.master_data_service,
                        "get_or_create_onu_type", fake_type)
    out = await sync_service.sync_onu_metadata_snmp(
        _Db(existing), SimpleNamespace(id=31), _MetaDriver(samples))
    return out, derived_calls


async def test_metadata_snmp_adopts_name_description_and_derived(monkeypatch):
    existing = _onu(name="Nama Lama", customer_name="Nama Lama",
                    device_name="Nama Lama", description="zone_Lama",
                    device_description="zone_Lama", onu_type="ALL-ONT")
    out, derived_calls = await _run_metadata(existing, [_meta_sample()], monkeypatch)
    assert existing.name == "Nama Device"
    assert existing.customer_name == "Nama Device"
    assert existing.description == "zone_Wonogiri_odb_WNG-01B0907"
    assert derived_calls == [({7}, set())]  # cocok serial: tidak ada posisi dikecualikan
    assert out["names_adopted"] == 1 and out["descriptions_adopted"] == 1
    assert out["relinked_splitter"] == 1


async def test_metadata_snmp_keeps_operator_edit_when_device_unchanged(monkeypatch):
    existing = _onu(name="Suntingan Operator", customer_name="Suntingan Operator",
                    device_name="Nama Device",
                    description="zone_Wonogiri_odb_WNG-01B0907",
                    device_description="zone_Wonogiri_odb_WNG-01B0907",
                    onu_type="ALL-ONT")
    out, derived_calls = await _run_metadata(existing, [_meta_sample()], monkeypatch)
    assert existing.name == "Suntingan Operator"
    assert out["names_adopted"] == 0 and derived_calls == []


async def test_metadata_snmp_first_observation_default_description(
        monkeypatch):
    # Item 22 jalur SNMP: baseline NULL dan deskripsi bawaan
    # perangkat pada observasi pertama tidak menandai turunan
    # deskripsi, jadi zone/splitter/external_id operator utuh.
    existing = _onu(name="test", customer_name="test",
                    device_name="test", description=None,
                    device_description=None, onu_type="ALL-ONT",
                    zone_id=146, splitter_id=912, splitter_port=1,
                    external_id="TEST00000001", config_state="success")
    out, derived_calls = await _run_metadata(
        existing,
        [_meta_sample(name="test", description="ONU-6:106")],
        monkeypatch)
    assert out["descriptions_adopted"] == 1
    assert derived_calls == []
    assert (existing.zone_id, existing.splitter_id,
            existing.splitter_port, existing.external_id) == \
        (146, 912, 1, "TEST00000001")
    assert existing.device_description == "ONU-6:106"


async def test_metadata_snmp_skips_serial_mismatch(monkeypatch):
    existing = _onu(name="Nama Lama", device_name="Nama Lama", onu_type="ALL-ONT")
    out, derived_calls = await _run_metadata(
        existing, [_meta_sample(serial_number="TEST99999999")], monkeypatch)
    assert existing.name == "Nama Lama"
    assert out["serial_mismatch_skipped"] == 1 and out["matched"] == 0
    assert derived_calls == []  # tidak ada deskripsi berubah: turunan tidak jalan


async def test_metadata_snmp_excludes_unverified_positions_from_provisioning(monkeypatch):
    """Posisi berserial tak cocok dikecualikan dari cermin provisioning yang
    ikut jalan lewat turunan deskripsi: profil/VLAN ONU device yang
    menempati posisi itu is not boleh menempel ke baris serial lama, walau
    ONU lain on siklus yang sama memicu sinkron turunan."""
    from app.services import onboarding_sync

    matched_onu = _onu(name="Nama Lama", customer_name="Nama Lama",
                       device_name="Nama Lama", description="zone_Lama",
                       device_description="zone_Lama", onu_type="ALL-ONT")
    reused_onu = _onu(id=8, serial_number="TEST00000002", name="Penghuni Lama",
                      device_name="Penghuni Lama", onu_type="ALL-ONT")
    derived_calls = []

    async def fake_by_position(_db, _olt_id):
        return {(6, 1, 40): matched_onu, (6, 1, 41): reused_onu}

    async def fake_derived(_db, _olt, _driver, *, create_master=True,
                           description_changed_ids=None,
                           provisioning_exclude_positions=None, claim=None):
        derived_calls.append((set(description_changed_ids or set()),
                              set(provisioning_exclude_positions or set())))
        return {}

    async def fake_type(_db, _name):
        return SimpleNamespace(id=99)

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync, "sync_onu_metadata", fake_derived)
    monkeypatch.setattr(sync_service.master_data_service,
                        "get_or_create_onu_type", fake_type)
    out = await sync_service.sync_onu_metadata_snmp(
        _Db(matched_onu), SimpleNamespace(id=31),
        _MetaDriver([_meta_sample(),
                     _meta_sample(onu_id=41, serial_number="TEST99999999")]))
    assert out["matched"] == 1 and out["serial_mismatch_skipped"] == 1
    assert reused_onu.name == "Penghuni Lama"  # metadata ONU asing tidak diterapkan
    assert derived_calls == [({7}, {(6, 1, 41)})]


async def test_metadata_snmp_empty_walk_changes_nothing(monkeypatch):
    existing = _onu(name="Nama Lama", device_name="Nama Lama")
    out, derived_calls = await _run_metadata(existing, [], monkeypatch)
    assert existing.name == "Nama Lama"
    assert out["samples"] == 0 and derived_calls == []
