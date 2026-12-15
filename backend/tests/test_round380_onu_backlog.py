"""Putaran 380, item 4 antrean test ONU FHTTC19C689D.

Authorize yang gagal meninggalkan baris config_state failed berisi
pilihan operator (VLAN internet, profil speed, zone, splitter,
external_id). Sinkron sesudahnya tidak boleh menghapus pilihan itu
dari bukti ketiadaan di perangkat, dan resync baris seperti itu
tidak boleh mengklaim sukses tanpa templat/WAN: resync tanpa VLAN
WAN ditolak di muka, kegagalan enqueue rantai onu_mode sesudah
authorize terbukti juga gagal jujur.

Semua fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""

import contextlib
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.types import DriverResult, OltProvisioning, OnuProvisioning
from app.models.onu import Onu
from app.services import onboarding_sync, onu_service


class _Olt:
    id = 31
    owner_id = 1


def _onu_row(**kw):
    onu = Onu(olt_id=31, pon_port_id=9, onu_index=106,
              serial_number="TEST00000380")
    onu.id = 7370
    for key, value in kw.items():
        setattr(onu, key, value)
    return onu


# --- (a) cermin provisioning tidak mengosongkan niat operator -------------

class _ProvDb:
    def __init__(self, vlan_rows=()):
        self.vlan_rows = vlan_rows

    async def execute(self, stmt):
        rows = self.vlan_rows

        class _Rv:
            def scalars(self_inner):
                return iter(rows)

            def all(self_inner):
                return list(rows)
        return _Rv()


async def _run_provisioning(monkeypatch, onu, item, *, profiles, vlan_rows=()):
    async def fake_by_position(db, olt_id, onus):
        return {(2, 6, 106): onu}

    profile_calls = []

    async def fake_profile(db, olt_id, device_name, direction, kbps):
        profile_calls.append((device_name, direction))
        return SimpleNamespace(id=999)

    monkeypatch.setattr(onboarding_sync, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync.speed_profile_service,
                        "get_or_create_from_device", fake_profile)
    provisioning = OltProvisioning(
        profiles=profiles, onus=[item], vlan_rows_decoded=5)
    stats = await onboarding_sync._provisioning_from_snmp(
        _ProvDb(vlan_rows), _Olt(), provisioning, [onu], datetime.now(UTC))
    return stats, profile_calls


async def test_provisioning_mirror_keeps_operator_intent_on_failed_row(monkeypatch):
    """Perangkat belum punya service-port/profil karena authorize
    gagal sebelum templat terpasang: ketiadaan itu bukan bukti
    operator mencabut pilihannya."""
    onu = _onu_row(
        config_state="failed", vlan_id=70,
        download_speed_profile_id=138, upload_speed_profile_id=139,
        line_profile_id="HFA_Lite_DN", srv_profile_id="HFA_Lite_UP",
        service_vlan_ids=[68], distance_m=None)
    item = OnuProvisioning(slot=2, port=6, onu_id=106,
                           download_profile=None, upload_profile=None,
                           vlan_ids=[], distance_m=850)
    profiles = [
        SimpleNamespace(name="HFA_Lite_DN", direction="download", kbps=10240),
        SimpleNamespace(name="HFA_Lite_UP", direction="upload", kbps=10240),
    ]
    await _run_provisioning(monkeypatch, onu, item, profiles=profiles)
    assert onu.vlan_id == 70
    assert onu.download_speed_profile_id == 138
    assert onu.upload_speed_profile_id == 139
    assert onu.line_profile_id == "HFA_Lite_DN"
    assert onu.srv_profile_id == "HFA_Lite_UP"
    # Telemetri perangkat tetap jujur: daftar service-port dan jarak
    # mengikuti perangkat apa adanya.
    assert onu.service_vlan_ids == []
    assert onu.distance_m == 850


async def test_provisioning_positive_device_values_do_not_override_intent(monkeypatch):
    """Nilai positif perangkat pada baris non-success juga dilewati:
    niat operator menang sampai resync membuktikan templatnya,
    bukan ditimpa cermin di tengah jalan."""
    onu = _onu_row(
        config_state="failed", vlan_id=70,
        download_speed_profile_id=138, upload_speed_profile_id=139,
        line_profile_id="HFA_Lite_DN", srv_profile_id="HFA_Lite_UP",
        service_vlan_ids=[])
    item = OnuProvisioning(slot=2, port=6, onu_id=106,
                           download_profile="LAIN_DN", upload_profile="LAIN_UP",
                           vlan_ids=[200], distance_m=900)
    profiles = [
        SimpleNamespace(name="LAIN_DN", direction="download", kbps=20480),
        SimpleNamespace(name="LAIN_UP", direction="upload", kbps=20480),
    ]
    vlan_rows = [SimpleNamespace(id=71, vlan_id=200, type="internet",
                                 is_active=True)]
    _stats, profile_calls = await _run_provisioning(
        monkeypatch, onu, item, profiles=profiles, vlan_rows=vlan_rows)
    assert onu.vlan_id == 70
    assert onu.download_speed_profile_id == 138
    assert onu.upload_speed_profile_id == 139
    assert profile_calls == []  # master profil perangkat tidak dibuat
    assert onu.service_vlan_ids == [200]  # telemetri tetap diperbarui


# --- (b) overwrite deskripsi tidak mengosongkan kolom operator ------------

class _MetaDb:
    async def execute(self, stmt):
        class _R:
            def scalars(self_inner):
                return iter(())

            def __iter__(self_inner):
                return iter(())
        return _R()

    async def scalar(self, stmt):
        return None


async def test_description_overwrite_keeps_operator_columns_on_failed_row():
    """Authorize menulis deskripsi polos ke perangkat; token
    zone/odb/extid yang hilang dari deskripsi itu bukan bukti
    operator melepas zone/splitter/external_id pilihannya."""
    onu = _onu_row(
        config_state="failed", description="test",
        zone_id=146, splitter_id=912, splitter_port=1,
        address="Alamat operator", contact="0812000000",
        external_id="TEST00000380")
    await onboarding_sync._metadata_from_description(
        _MetaDb(), _Olt(), [onu], create_master=True,
        description_changed_ids={7370})
    assert onu.zone_id == 146
    assert onu.splitter_id == 912
    assert onu.splitter_port == 1
    assert onu.address == "Alamat operator"
    assert onu.contact == "0812000000"
    assert onu.external_id == "TEST00000380"


async def test_description_fill_empty_still_works_on_failed_row():
    """Isi-kosong tetap boleh pada baris failed: kolom yang memang
    kosong diisi dari deskripsi perangkat."""
    onu = _onu_row(config_state="failed", description="Jl. Uji 380",
                   zone_id=None, splitter_id=None, address=None,
                   contact=None, external_id=None)
    await onboarding_sync._metadata_from_description(
        _MetaDb(), _Olt(), [onu], create_master=True,
        description_changed_ids={7370})
    assert onu.address == "Jl. Uji 380"


# --- (c) resync/authorize wan_mode tanpa VLAN WAN ditolak di muka ---------

class _WorkerDb:
    def __init__(self, user=None):
        self.user = user
        self.committed = 0
        self.no_autoflush = contextlib.nullcontext()

    async def get(self, model, pk):
        if model.__name__ == "User":
            return self.user
        return SimpleNamespace(id=pk, max_onu_per_port=128)

    async def flush(self):
        pass

    async def commit(self):
        self.committed += 1

    async def rollback(self):
        pass

    def add(self, _obj):
        pass

    async def execute(self, stmt):
        if "users" in str(stmt):
            # Aktor lima kolom load_actor (putaran 593).
            user = self.user
            row = ((user.id, user.role, None, None, True)
                   if user is not None else None)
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
        id=7370, olt_id=31, pon_port_id=9, onu_index=106,
        serial_number="TEST00000380", auth_type="sn", onu_type="ALL-ONT",
        name="test", description="test", loid=None, vlan_id=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None,
        config_state="failed", wan_mode="pppoe", onu_mode="routing",
        wan_vlan=None, pppoe_username="test", pppoe_password_enc=None,
        wan_ip_address=None, wan_subnet_mask=None, wan_gateway=None,
        wan_dns=None, wan_remote_access=False, mgmt_ip_mode="dhcp",
        mgmt_subnet_mask=None, mgmt_gateway=None, tr069_profile_id=None,
        config_method="omci", registered_at=None, registered_by=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _patch_worker(monkeypatch, onu):
    pon = SimpleNamespace(id=9, slot=2, port=6, max_onus=128)

    async def fake_load(db, job):
        return onu, pon

    async def fake_serial_taken(db, olt_id, serial, exclude_id=None):
        return False

    async def fake_exists_index(db, pon_id, index, exclude_id=None):
        return False

    async def fake_lock_profiles(db, ids):
        return {}

    async def fake_mgmt_numbers(db, olt_id):
        return []

    async def fake_claim_owned(db, job_id, started_at):
        return True

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_serial_taken)
    monkeypatch.setattr(onu_service.onu_repo, "exists_index", fake_exists_index)
    monkeypatch.setattr(onu_service.onu_repo, "lock_speed_profiles_share",
                        fake_lock_profiles)
    monkeypatch.setattr(onu_service.onu_repo, "management_vlan_numbers",
                        fake_mgmt_numbers)
    monkeypatch.setattr(onu_service.job_repo, "claim_owned", fake_claim_owned)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)


def _job(job_type):
    return SimpleNamespace(id=233152, job_type=job_type, payload={},
                           created_by=1, started_at=None)


async def test_resync_pppoe_without_wan_vlan_rejected_before_driver(monkeypatch):
    onu = _worker_onu()
    _patch_worker(monkeypatch, onu)
    driver = _Driver()
    with pytest.raises(ValidationAppError, match="VLAN"):
        await onu_service.resync_onu(_WorkerDb(), _job("resync_onu"), driver)
    assert driver.authorize_calls == []
    assert onu.config_state == "failed"


async def test_authorize_pppoe_without_wan_vlan_marks_failed(monkeypatch):
    onu = _worker_onu(config_state="configuring")
    _patch_worker(monkeypatch, onu)
    driver = _Driver()
    with pytest.raises(ValidationAppError, match="VLAN"):
        await onu_service.authorize_onu(
            _WorkerDb(), _job("authorize_onu"), driver)
    assert driver.authorize_calls == []
    assert onu.config_state == "failed"


async def test_resync_enqueue_gate_rejects_pppoe_without_wan_vlan():
    """Penolakan di pintu enqueue (422 sebelum job dibuat), pola
    cabang resync PON penuh yang sudah ada."""
    onu = SimpleNamespace(
        id=7370, olt_id=31, pon_port_id=9, onu_index=106,
        serial_number="TEST00000380", vlan_id=None, splitter_id=None,
        wan_mode="pppoe", wan_vlan=None)
    with pytest.raises(ValidationAppError, match="VLAN"):
        await onu_service._validate_job_payload(
            _WorkerDb(), onu, "resync_onu", {})


async def test_chained_onu_mode_enqueue_failure_is_not_silent_success(monkeypatch):
    """Authorize terbukti tetapi rantai onu_mode gagal diantrekan:
    job gagal jujur dan baris tidak diklaim success penuh."""
    onu = _worker_onu(wan_vlan=68)
    _patch_worker(monkeypatch, onu)

    async def fake_enqueue(db, onu_id, job_type, user, payload):
        raise ValidationAppError("WAN VLAN must be selected (1-4094)")

    monkeypatch.setattr(onu_service, "enqueue_onu_job_by_id", fake_enqueue)
    driver = _Driver()
    db = _WorkerDb(user=SimpleNamespace(id=1, role="admin"))
    with pytest.raises(ValidationAppError, match="VLAN"):
        await onu_service.resync_onu(db, _job("resync_onu"), driver)
    assert len(driver.authorize_calls) == 1
    assert onu.config_state == "failed"


# --- (d) resync warisan tanpa wan_mode tetap jalan ------------------------

async def test_legacy_resync_without_wan_mode_still_runs(monkeypatch):
    """Baris warisan bridging lama tanpa wan_mode dan tanpa vlan_id:
    resync dasar tetap boleh jalan seperti sebelumnya."""
    onu = _worker_onu(wan_mode=None, onu_mode="bridging",
                      pppoe_username=None)
    _patch_worker(monkeypatch, onu)
    driver = _Driver()
    out = await onu_service.resync_onu(_WorkerDb(), _job("resync_onu"), driver)
    assert len(driver.authorize_calls) == 1
    assert driver.authorize_calls[0].vlan_id is None
    assert onu.config_state == "success"
    assert out["raw_command"] == "onu 106 ..."
